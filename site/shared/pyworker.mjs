// Web Worker: loads Python (Pyodide) plus one demo's source, then answers the page's /api/ calls.
import { loadPyodide } from "/pyodide/pyodide.mjs";

const PR_URL = /^https:\/\/github\.com\/([\w.-]+)\/([\w.-]+)\/pull\/(\d+)\/?$/;
let py, handle, demo;

async function bytes(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: HTTP ${r.status}`);
  return r.arrayBuffer();
}

async function boot(name) {
  demo = name;
  const t0 = performance.now();
  postMessage({ type: "status", text: "Starting Python in your browser…" });
  py = await loadPyodide({ indexURL: "/pyodide/" });
  postMessage({ type: "status", text: "Loading the demo code…" });
  const [vendor, src, adapter] = await Promise.all([bytes("/vendor.zip"), bytes(`/${name}/src.zip`), fetch("/shared/adapter.py").then((r) => r.text())]);
  py.unpackArchive(vendor, "zip", { extractDir: "/vendor" });
  py.unpackArchive(src, "zip", { extractDir: "/app" });
  py.FS.writeFile("/adapter.py", adapter);
  py.runPython(`import sys; sys.path[:0] = ["/vendor", "/"]`);
  const mod = py.pyimport("adapter");
  mod.boot(name);
  handle = mod.handle;
  postMessage({ type: "status", ready: true, ms: Math.round(performance.now() - t0) });
}

// compliance console only: fetch a public PR from GitHub's API in the browser (no credentials).
async function githubPR(body) {
  let req;
  try { req = JSON.parse(body || "{}"); } catch { return null; }
  if (!req.url) return null;
  const m = PR_URL.exec(String(req.url).trim());
  if (!m) return { error: [400, "Enter a GitHub pull request link like https://github.com/owner/repo/pull/123"] };
  const [, owner, repo, number] = m;
  const api = `https://api.github.com/repos/${owner}/${repo}/pulls/${number}`;
  const [meta, diff] = await Promise.all([
    fetch(api, { headers: { Accept: "application/vnd.github+json" } }),
    fetch(api, { headers: { Accept: "application/vnd.github.diff" } }),
  ]);
  if (!meta.ok || !diff.ok) {
    const s = meta.ok ? diff.status : meta.status;
    const why = s === 404 ? "PR not found (the browser version only reads public repositories)."
      : s === 403 || s === 429 ? "GitHub's anonymous rate limit was reached for your network (60 requests an hour). Try again later."
      : `GitHub answered HTTP ${s}.`;
    return { error: [502, `Could not load the PR from GitHub: ${why}`] };
  }
  return { gh: JSON.stringify({ meta: await meta.json(), diff: await diff.text(), repo: `${owner}/${repo}`, number: Number(number) }) };
}

let ready;
onmessage = async (e) => {
  const m = e.data;
  if (m.type === "init") {
    ready = boot(m.demo).catch((err) => { postMessage({ type: "status", error: String(err) }); throw err; });
    return;
  }
  const reply = (status, body, ctype = "application/json") => postMessage({ id: m.id, status, ctype, body });
  try {
    await ready;
    let gh = "";
    if (demo === "compliance-review" && m.method === "POST" && m.path === "/api/review") {
      const r = await githubPR(m.body);
      if (r?.error) return reply(r.error[0], JSON.stringify({ error: r.error[1] }));
      gh = r?.gh || "";
    }
    const out = JSON.parse(handle(m.method, m.path, m.body || "", gh));
    reply(out.status, out.body, out.ctype);
  } catch (err) {
    reply(500, JSON.stringify({ error: "The in-browser Python runtime failed.", detail: String(err).slice(-400) }));
  }
};
