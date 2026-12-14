"""Assemble dist/ (the static site) from site/, Pyodide, and the five demo repos next to this one.

Each demo is taken from its repo's committed HEAD (git archive), so the site matches what is on
GitHub. The demo's own ui/index.html and ui/app.js are used as they are, with two edits: app.js is
loaded relatively, and pyshim.js is loaded first so the page's /api/ calls go to in-browser Python.
Standard library only.
"""
from __future__ import annotations

import html
import io
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECTS = HERE.parent
DIST = HERE / "dist"
PYODIDE = HERE / "node_modules" / "pyodide"
PYODIDE_FILES = ["pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json"]
VENDOR = ["yaml", "rich"]  # pure-Python runtime deps of the demos
GITHUB = "https://github.com/tkc410"

# Wording that describes the local server and is not true in the browser build.
PAGE_EDITS = {
    "compliance-review": [(
        "Fetches the PR with your <code>gh</code> login, checks out its head commit locally, and runs R1–R10.",
        "Your browser fetches a public PR from GitHub's API, applies its diff to this repo's sample pipeline, "
        "and runs R1–R10 here in the page. Works for PRs against tkc410/compliance-review-skill and its forks.",
    )],
}

DEMOS = [
    {"slug": "taintguard", "repo": "taintguard", "problem": "Prompt injection",
     "pitch": "An email tells the agent to forward your invoices to an attacker. taintguard records where every "
              "tool argument came from and blocks the call when an untrusted source chose it.",
     "result": "Attack success drops from 92.7% to 7.3% on 41 attacks, and the misses are listed openly.",
     "try": "Run inbox_forward, then turn the guard off and run it again."},
    {"slug": "agentmeter", "repo": "agentmeter", "problem": "Runaway agents and surprise bills",
     "pitch": "Loops, retry storms and context blow-ups burn money quietly. agentmeter is a circuit breaker "
              "with budgets and loop detectors, and every stop comes with a reason and a receipt.",
     "result": "On the bench it saves 88% of spend, stops 5 of 5 failing runs and never stops a healthy one.",
     "try": "Run search_loop and watch the gauges, then open Bench."},
    {"slug": "piishield", "repo": "piishield", "problem": "Private data sent to AI providers",
     "pitch": "Names, cards and API keys end up in prompts. piishield swaps them for placeholders like "
              "<EMAIL_1>, puts the real values back in the reply, and blocks secrets outright.",
     "result": "Cards, SSNs and secrets are caught at 100% on the synthetic eval, and the weak spots are reported.",
     "try": "Type your own text in the prompt box, or try pasted_key."},
    {"slug": "harness", "repo": "harness-demo", "problem": "Trusting a multi-agent system",
     "pitch": "A harness around specialist agents: an independent verifier, scored decision lanes, receipts, "
              "a person approving risky actions, and a drift alarm that switches auto-approval off.",
     "result": "Every job leaves a receipt that shows who decided, on what evidence, and why.",
     "try": "Run the injection case, then open Gate & drift."},
    {"slug": "repo-brief", "repo": "repo-brief", "problem": "Onboarding to an unfamiliar codebase",
     "pitch": "Dropped into a new customer repo, you need the lay of the land fast. repo-brief reads the tree and "
              "reports what it is, where to start, what to handle with care (auth, payments, raw SQL), and the hotspots.",
     "result": "A day-one landing brief from deterministic analysis; the model adds judgement on top, never instead.",
     "try": "Open claims-api (a backend) and agent-portal (a frontend) and compare their briefs."},
    {"slug": "scope-shaper", "repo": "scope-shaper", "problem": "Scoping an ambiguous ask",
     "pitch": "Customer notes are vague and full of holes. scope-shaper pulls out deliverables, assumptions and risks, "
              "then runs a gap finder that flags the questions you must answer before design can start.",
     "result": "A structured scope plus the blocking open questions a vague ask leaves unanswered; paste your own notes too.",
     "try": "Open the vague chatbot-poc to watch the gap finder light up, then the well-scoped one for contrast."},
    {"slug": "data-profiler", "repo": "data-profiler", "problem": "Understanding a customer data dump",
     "pitch": "Handed a messy CSV, you need its shape and its landmines before anything touches a model. data-profiler "
              "reads it locally and reports schema, data quality, and which columns hold PII (emails, cards, SSNs).",
     "result": "A full profile with per-column sensitivity flags and mask/drop/review calls; sensitive values are never shown.",
     "try": "Profile customers.csv to see the PII flags, or paste your own CSV. Nothing leaves your browser."},
    {"slug": "status-rollup", "repo": "status-rollup", "problem": "Reporting across many engagements",
     "pitch": "An FDE manager reports two ways at once: an honest internal exec summary and a customer-safe update. "
              "status-rollup rolls up per-engagement status into both, and the customer view can't leak internal notes.",
     "result": "One portfolio RAG dashboard plus per-customer updates; the internal/customer split is enforced, not trusted.",
     "try": "Open the red account (initech-chatbot) and compare its internal summary with its customer update."},
    {"slug": "compliance-review", "repo": "compliance-review-skill", "problem": "Reviewing AI pipeline changes",
     "pitch": "Deterministic rules check a pull request to an AI pipeline (thresholds, prompts, tools, eval "
              "evidence) before any model review runs.",
     "result": "The bad sample PR fails 3 rules (R3, R4, R6) and the CI gate blocks it, and the good one passes.",
     "try": "Review both sample PRs, or paste a link to a PR on the GitHub repo."},
]


def run(*cmd: str, cwd: Path | None = None) -> bytes:
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True).stdout


def site_packages() -> Path:
    for venv in (PROJECTS / "harness-demo" / ".venv", PROJECTS / "compliance-review-skill" / ".venv"):
        for sp in venv.glob("lib/python*/site-packages"):
            if all((sp / p).is_dir() for p in VENDOR):
                return sp
    sys.exit("build: need a venv with " + ", ".join(VENDOR) + " (run `uv sync` in ../harness-demo)")


def vendor_zip() -> bytes:
    sp, buf = site_packages(), io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for pkg in VENDOR:
            for f in sorted((sp / pkg).rglob("*")):
                if f.is_file() and f.suffix not in (".so", ".pyc", ".pyd", ".c", ".h") and "__pycache__" not in f.parts:
                    z.write(f, f.relative_to(sp).as_posix())
    return buf.getvalue()


def demo_page(repo: Path, slug: str) -> tuple[str, str]:
    page = run("git", "show", "HEAD:ui/index.html", cwd=repo).decode()
    app = run("git", "show", "HEAD:ui/app.js", cwd=repo).decode()
    tag = '<script src="/app.js"></script>'
    if page.count(tag) != 1:
        sys.exit(f"build: {repo.name}/ui/index.html should load {tag} exactly once")
    page = page.replace(tag, f'<script src="/shared/pyshim.js" data-demo="{slug}"></script>\n<script src="app.js"></script>')
    for before, after in PAGE_EDITS.get(slug, []):
        if page.count(before) != 1:
            sys.exit(f"build: {slug}: expected text not found in ui/index.html: {before[:60]!r}")
        page = page.replace(before, after)
    return page, app


# The landing page shows two groups: the original "AI failure mode" demos, and the forward-deployed
# engineering toolkit. Each group is rendered as its own titled section; order within a group follows
# the slug order here.
GROUPS = [
    {"id": "failure-modes", "title": "Common AI failure modes",
     "intro": "Each demo takes one problem most AI teams run into and handles it with plain, testable code "
              "around the model, not a cleverer prompt.",
     "slugs": ["taintguard", "agentmeter", "piishield", "harness", "compliance-review"]},
    {"id": "fde-toolkit", "title": "Forward-deployed engineering toolkit",
     "intro": "Day-to-day tools for engineers and managers embedded with a customer: land in an unfamiliar "
              "codebase, scope an ambiguous ask, understand a data dump, and report across engagements. "
              "Each is also a Claude Code skill — the demo runs the same deterministic core the skill does.",
     "slugs": ["repo-brief", "scope-shaper", "data-profiler", "status-rollup"]},
]


def _card(d: dict) -> str:
    e = {k: html.escape(str(v)) for k, v in d.items()}
    return f"""<article class="card">
  <div class="problem">{e['problem']}</div>
  <h2><a href="/{e['slug']}/">{e['repo']}</a></h2>
  <p>{e['pitch']}</p>
  <p class="result">{e['result']}</p>
  <p class="try"><b>Try:</b> {e['try']}</p>
  <div class="links"><a class="btn" href="/{e['slug']}/">Open the demo →</a>
    <a href="{GITHUB}/{e['repo']}">Source on GitHub</a> <code title="commit this build uses">{e['sha']}</code></div>
</article>"""


def cards(built: list[dict]) -> str:
    by_slug = {d["slug"]: d for d in built}
    placed, sections = set(), []
    for g in GROUPS:
        chosen = [by_slug[s] for s in g["slugs"] if s in by_slug]
        placed.update(d["slug"] for d in chosen)
        if not chosen:
            continue
        cards_html = "\n".join(_card(d) for d in chosen)
        sections.append(f"""<section class="group">
  <h2 class="group-title">{html.escape(g['title'])}</h2>
  <p class="group-intro">{html.escape(g['intro'])}</p>
  <div class="grid">
{cards_html}
  </div>
</section>""")
    leftover = [d for d in built if d["slug"] not in placed]
    if leftover:  # any demo not assigned to a group still shows up
        sections.append('<section class="group"><h2 class="group-title">More</h2><div class="grid">\n'
                        + "\n".join(_card(d) for d in leftover) + "\n</div></section>")
    return "\n".join(sections)


def main() -> None:
    if not PYODIDE.is_dir():
        sys.exit("build: run `npm install` first (Pyodide comes from the pyodide npm package)")
    shutil.rmtree(DIST, ignore_errors=True)
    shutil.copytree(HERE / "site", DIST)
    (DIST / "pyodide").mkdir()
    for f in PYODIDE_FILES:
        shutil.copy2(PYODIDE / f, DIST / "pyodide" / f)
    (DIST / "vendor.zip").write_bytes(vendor_zip())

    built = []
    for d in DEMOS:
        repo = PROJECTS / d["repo"]
        if run("git", "status", "--porcelain", cwd=repo).strip():
            print(f"build: note: {d['repo']} has uncommitted changes; the site uses its last commit", file=sys.stderr)
        out = DIST / d["slug"]
        out.mkdir()
        (out / "src.zip").write_bytes(run("git", "archive", "--format=zip", "HEAD", cwd=repo))
        page, app = demo_page(repo, d["slug"])
        (out / "index.html").write_text(page)
        (out / "app.js").write_text(app)
        built.append({**d, "sha": run("git", "rev-parse", "--short=7", "HEAD", cwd=repo).decode().strip()})

    index = DIST / "index.html"
    index.write_text(index.read_text().replace("<!-- DEMOS -->", cards(built)))
    (DIST / "build.json").write_text(json.dumps({d["slug"]: {"repo": d["repo"], "sha": d["sha"]} for d in built}, indent=2) + "\n")
    size = sum(f.stat().st_size for f in DIST.rglob("*") if f.is_file())
    print(f"built dist/: {len(built)} demos, {size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
