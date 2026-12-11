"""Run a demo's unmodified ui/server.py inside Pyodide (Python compiled to WebAssembly).

The page's own app.js still calls /api/...; pyshim.js routes those calls to a Web Worker, which calls
handle() here. handle() drives the demo's http.server Handler with an in-memory request, so the demo
code is exactly what the repo ships. Browsers have no processes, threads or blocking I/O, so this
module swaps in synchronous stand-ins before the demo loads:

* asyncio.run       -> a small synchronous event loop (the demos' mock models never wait on I/O)
* threading.Thread  -> start() runs the target immediately
* time.sleep        -> no-op (the demos only sleep to pace animations)
* subprocess.run    -> `python script.py` / `python -m mod` run in-process; `git apply` is a pure-Python
                       unified-diff applier; anything else is reported as unavailable
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import importlib.util
import io
import json
import os
import re
import runpy
import subprocess
import sys
import threading
import time
import traceback
import types
from email.message import Message
from pathlib import Path

APP = Path("/app")
_server = None


# ---------------------------------------------------------------- asyncio without an event loop host
class SyncLoop(asyncio.AbstractEventLoop):
    """Runs callbacks in order until the main future is done. Timers fire immediately (simulated time)."""

    def __init__(self):
        self._ready = collections.deque()
        self._running = False
        self._closed = False

    def call_soon(self, callback, *args, context=None):
        h = asyncio.Handle(callback, args, self, context)
        self._ready.append(h)
        return h

    def call_later(self, delay, callback, *args, context=None):
        return self.call_soon(callback, *args, context=context)

    def call_at(self, when, callback, *args, context=None):
        return self.call_soon(callback, *args, context=context)

    def call_soon_threadsafe(self, callback, *args, context=None):
        return self.call_soon(callback, *args, context=context)

    def time(self):
        return time.monotonic()

    def create_future(self):
        return asyncio.Future(loop=self)

    def create_task(self, coro, *, name=None, context=None, **kw):
        return asyncio.Task(coro, loop=self, name=name, context=context)

    def run_in_executor(self, executor, func, *args):
        fut = self.create_future()
        try:
            fut.set_result(func(*args))
        except BaseException as e:  # noqa: BLE001
            fut.set_exception(e)
        return fut

    def get_debug(self):
        return False

    def set_debug(self, enabled):
        pass

    def is_running(self):
        return self._running

    def is_closed(self):
        return self._closed

    def close(self):
        self._closed = True

    def call_exception_handler(self, context):
        msg = context.get("message", "")
        exc = context.get("exception")
        print(f"asyncio: {msg} {exc!r}" if exc else f"asyncio: {msg}", file=sys.stderr)

    def default_exception_handler(self, context):
        self.call_exception_handler(context)

    async def shutdown_asyncgens(self):
        pass

    async def shutdown_default_executor(self, timeout=None):
        pass

    def run_until_complete(self, future):
        fut = asyncio.ensure_future(future, loop=self)
        asyncio.events._set_running_loop(self)
        self._running = True
        try:
            while not fut.done():
                if not self._ready:
                    raise RuntimeError("event loop stalled: the code waited on I/O the browser build cannot do")
                h = self._ready.popleft()
                if not h._cancelled:
                    h._run()
        finally:
            self._running = False
            asyncio.events._set_running_loop(None)
        return fut.result()


def _asyncio_run(main, *, debug=None, loop_factory=None):
    loop = SyncLoop()
    try:
        return loop.run_until_complete(main)
    finally:
        loop.close()


# ---------------------------------------------------------------- threads and sleep
def _thread_start(self):
    self._ab_done = True
    self.run()


threading.Thread.start = _thread_start
threading.Thread.join = lambda self, timeout=None: None
threading.Thread.is_alive = lambda self: False
time.sleep = lambda seconds: None
asyncio.run = _asyncio_run


# ---------------------------------------------------------------- git apply, in pure Python
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def apply_patch(text: str, root: Path, strip: int = 1) -> list[str]:
    """Apply a unified diff (git diff output) under root. Raises ValueError if any hunk does not apply."""
    def path_of(spec: str) -> str | None:
        spec = spec.split("\t")[0].strip()
        if spec == "/dev/null":
            return None
        return "/".join(spec.split("/")[strip:])

    lines = text.splitlines()
    i, touched = 0, []
    while i < len(lines):
        if not lines[i].startswith("--- "):
            i += 1
            continue
        old, new = path_of(lines[i][4:]), path_of(lines[i + 1][4:])
        i += 2
        target = root / (new or old)
        if ".." in Path(new or old).parts:
            raise ValueError(f"{new or old}: path outside the project")
        src = target.read_text().splitlines() if old is not None and target.exists() else []
        if old is not None and not (root / old).exists():
            raise ValueError(f"{old}: does not exist in the project")
        out, pos = list(src), 0
        offset = 0
        while i < len(lines) and lines[i].startswith("@@"):
            m = HUNK.match(lines[i])
            if not m:
                raise ValueError(f"bad hunk header: {lines[i]}")
            i += 1
            need_old = int(m.group(2)) if m.group(2) is not None else 1
            need_new = int(m.group(4)) if m.group(4) is not None else 1
            before, after = [], []
            while i < len(lines) and (len(before) < need_old or len(after) < need_new or lines[i].startswith("\\")):
                ln = lines[i]
                if ln.startswith("\\"):
                    pass
                elif ln.startswith("-"):
                    before.append(ln[1:])
                elif ln.startswith("+"):
                    after.append(ln[1:])
                else:  # context line (a blank context line may have lost its leading space)
                    before.append(ln[1:])
                    after.append(ln[1:])
                i += 1
            want = int(m.group(1)) - 1 + offset if before else int(m.group(1)) + offset
            at = _find(out, before, max(want, 0), pos)
            if at is None:
                raise ValueError(f"{new or old}: hunk at line {m.group(1)} does not apply")
            out[at:at + len(before)] = after
            offset += len(after) - len(before)
            pos = at + len(after)
        if new is None:
            target.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("\n".join(out) + ("\n" if out else ""))
        touched.append(new or old)
    if not touched:
        raise ValueError("no file changes found in the patch")
    return touched


def _find(lines, block, want, floor):
    if not block:
        return min(want, len(lines))
    n = len(block)
    for d in range(0, len(lines) + 1):
        for at in (want - d, want + d) if d else (want,):
            if floor <= at <= len(lines) - n and lines[at:at + n] == block:
                return at
    return None


# ---------------------------------------------------------------- subprocess, in-process
@contextlib.contextmanager
def _process_state(cwd, env, argv, path0):
    saved = (os.getcwd(), dict(os.environ), sys.argv, list(sys.path))
    try:
        if cwd:
            os.chdir(cwd)
        if env:
            os.environ.clear()
            os.environ.update({k: str(v) for k, v in env.items()})
        sys.argv = argv
        sys.path.insert(0, path0)
        yield
    finally:
        os.chdir(saved[0])
        os.environ.clear()
        os.environ.update(saved[1])
        sys.argv = saved[2]
        sys.path[:] = saved[3]


def _run_python(args, cwd, env):
    out, err, rc = io.StringIO(), io.StringIO(), 0
    if args and args[0] == "-m":
        argv, path0, runner = [args[1], *args[2:]], str(cwd or os.getcwd()), lambda: runpy.run_module(args[1], run_name="__main__", alter_sys=True)
    else:
        script = str(Path(cwd or os.getcwd()) / args[0])
        argv, path0, runner = [script, *args[1:]], str(Path(script).parent), lambda: runpy.run_path(script, run_name="__main__")
    with _process_state(cwd, env, argv, path0), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            runner()
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        except BaseException:  # noqa: BLE001
            traceback.print_exc()
            rc = 1
    return rc, out.getvalue(), err.getvalue()


def _subprocess_run(cmd, *args, cwd=None, env=None, check=False, text=None, universal_newlines=None, **kw):
    cmd = [str(c) for c in cmd]
    exe = Path(cmd[0]).name
    if cmd[0] == sys.executable or exe.startswith("python"):
        rc, out, err = _run_python(cmd[1:], cwd, env)
    elif exe == "git" and "apply" in cmd:
        try:
            apply_patch(Path(cwd or ".", cmd[-1]).read_text(), Path(cwd or "."))
            rc, out, err = 0, "", ""
        except (ValueError, OSError) as e:
            rc, out, err = 1, "", f"error: patch failed: {e}\n"
    else:
        rc, out, err = 127, "", f"{exe}: not available when the demo runs in the browser\n"
    if not (text or universal_newlines):
        out, err = out.encode(), err.encode()
    if check and rc:
        raise subprocess.CalledProcessError(rc, cmd, out, err)
    return subprocess.CompletedProcess(cmd, rc, out, err)


subprocess.run = _subprocess_run


# ---------------------------------------------------------------- boot and request handling
def boot(demo: str) -> None:
    global _server
    os.environ["MODEL"] = "mock"
    os.environ.setdefault("COLUMNS", "120")
    os.chdir(APP)
    sys.path.insert(0, str(APP))
    spec = importlib.util.spec_from_file_location("demo_server", APP / "ui" / "server.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["demo_server"] = mod
    sys.argv = [str(APP / "ui" / "server.py")]
    spec.loader.exec_module(mod)
    _server = mod


def _call(method: str, path: str, body: str) -> tuple[int, str, str]:
    raw = (body or "").encode()
    h = _server.Handler.__new__(_server.Handler)
    h.rfile, h.wfile = io.BytesIO(raw), io.BytesIO()
    hdr = Message()
    hdr["Host"] = "localhost"
    hdr["Content-Type"] = "application/json"
    hdr["Content-Length"] = str(len(raw))
    h.headers, h.command, h.path = hdr, method, path
    h.request_version, h.requestline = "HTTP/1.1", f"{method} {path} HTTP/1.1"
    h.client_address = ("127.0.0.1", 0)
    h.server = types.SimpleNamespace(server_name="localhost", server_port=0)
    h.close_connection = True
    getattr(h, f"do_{method}")()
    head, _, payload = h.wfile.getvalue().partition(b"\r\n\r\n")
    status_line, *header_lines = head.decode("latin-1").split("\r\n")
    headers = {k.lower(): v for k, v in (ln.split(": ", 1) for ln in header_lines if ": " in ln)}
    return int(status_line.split()[1]), headers.get("content-type", "application/json"), payload.decode("utf-8", "replace")


def _review_remote(req: dict, gh: dict) -> tuple[int, str, str]:
    """compliance console: a public PR fetched by the browser from GitHub's API, reviewed as a patch."""
    S = _server
    meta, diff = gh["meta"], gh["diff"]
    if len(diff) > S.MAX_DIFF:
        return 413, "application/json", json.dumps({"error": "This PR's diff is too large for the console (512 KB max)."})
    if "diff --git" not in diff:
        return 422, "application/json", json.dumps({"error": "This PR has no file changes to review."})
    text = f"Title: {meta.get('title') or 'Untitled change'}\n\n{meta.get('body') or ''}\n\n{diff[diff.find('diff --git'):]}"
    status, receipt = S.run_review(text, req.get("llm", "mock"), None)
    if status == 422:
        receipt = {"error": "This PR's diff does not apply to the bundled sample-project. In the browser, the console "
                            "reviews a PR by applying its diff to this repo's sample pipeline, so it works for PRs "
                            "against tkc410/compliance-review-skill and its forks.",
                   "detail": receipt.get("detail", "")}
    if status == 200:
        url = meta.get("html_url") or req.get("url")
        receipt["source"].update({"patch": None, "pr_url": url, "repo": gh["repo"], "pr": gh["number"]})
        (S.RECEIPTS / f"review-{receipt['sha']}.json").write_text(json.dumps(receipt, indent=2) + "\n")
        receipt["_pr"] = {"title": meta.get("title") or "", "description": meta.get("body") or "",
                          "author": (meta.get("user") or {}).get("login"),
                          "state": "merged" if meta.get("merged_at") else meta.get("state"), "url": url,
                          "files": S.DIFF_FILE.findall(diff), "diff": diff[:S.MAX_DIFF]}
    return status, "application/json", json.dumps(receipt)


def handle(method: str, path: str, body: str, github_json: str = "") -> str:
    try:
        if github_json:
            status, ctype, payload = _review_remote(json.loads(body or "{}"), json.loads(github_json))
        else:
            status, ctype, payload = _call(method, path, body)
    except BaseException as e:  # noqa: BLE001
        status, ctype = 500, "application/json"
        payload = json.dumps({"error": "The demo raised an error in the browser build.",
                              "detail": f"{type(e).__name__}: {e}"[-400:]})
    return json.dumps({"status": status, "ctype": ctype, "body": payload})
