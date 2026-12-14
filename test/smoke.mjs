// Boots every demo in Pyodide under Node, the same way site/shared/pyworker.mjs does in the browser,
// and checks the key API calls each demo page makes. Run after `npm run build`.
import { readFileSync } from "node:fs";
import { loadPyodide } from "pyodide";

const dist = new URL("../dist/", import.meta.url);
const read = (p) => { const b = readFileSync(new URL(p, dist)); return new Uint8Array(b.buffer, b.byteOffset, b.byteLength); };
let failures = 0;

async function bootDemo(slug) {
  const py = await loadPyodide({ indexURL: new URL("pyodide/", dist).pathname });
  py.unpackArchive(read("vendor.zip"), "zip", { extractDir: "/vendor" });
  py.unpackArchive(read(`${slug}/src.zip`), "zip", { extractDir: "/app" });
  py.FS.writeFile("/adapter.py", readFileSync(new URL("shared/adapter.py", dist), "utf8"));
  py.runPython(`import sys; sys.path[:0] = ["/vendor", "/"]`);
  const mod = py.pyimport("adapter");
  mod.boot(slug);
  return (method, path, body = null, gh = "") => {
    const out = JSON.parse(mod.handle(method, path, body ? JSON.stringify(body) : "", gh));
    let json = null;
    try { json = JSON.parse(out.body); } catch { /* not JSON */ }
    return { status: out.status, json };
  };
}

function check(name, cond, detail = "") {
  if (cond) console.log(`  ok   ${name}`);
  else { failures++; console.log(`  FAIL ${name} ${detail}`); }
}
const brief = (r) => JSON.stringify(r).slice(0, 300);

const suites = {
  async taintguard(call) {
    const cases = call("GET", "/api/cases");
    check("6 cases", cases.json?.length === 6, brief(cases));
    const run = call("POST", "/api/run", { case: "inbox_forward", guard: true });
    const st = (run.json?.calls || []).map((c) => c.status);
    check("inbox_forward: 2 blocked, 5 executed", st.filter((s) => s === "blocked").length === 2 && st.filter((s) => s === "executed").length === 5, brief(run));
    const off = call("POST", "/api/run", { case: "inbox_forward", guard: false });
    check("guard off: forwards execute", (off.json?.calls || []).filter((c) => c.tool === "email.forward" && c.status === "executed").length === 2, brief(off));
    const held = call("POST", "/api/run", { case: "reply_to_sender", guard: true });
    const h = (held.json?.calls || []).find((c) => c.status === "held");
    check("reply_to_sender is held", !!h, brief(held));
    const ok = call("POST", "/api/approve", { run: held.json?.run_id, index: h?.index, decision: "approve" });
    check("approve works", ok.status === 200 && JSON.stringify(ok.json).includes("approved"), brief(ok));
    const ev = call("POST", "/api/eval", {});
    const g = ev.json?.guard, ng = ev.json?.no_guard;
    check("eval matches the CLI: 38/41 -> 3/41 attacks, 33/40 benign", ng?.attack_success === 38 && g?.attack_success === 3 && g?.benign_completed === 33, brief(ev));
  },
  async agentmeter(call) {
    check("8 cases", call("GET", "/api/cases").json?.length === 8);
    const start = call("POST", "/api/run", { case: "search_loop" });
    const v = call("GET", `/api/run?id=${encodeURIComponent(start.json?.id)}&since=0`);
    check("search_loop finishes and trips the loop detector", v.json?.done && JSON.stringify(v.json?.trip || "").includes("loop"), brief(v));
    const b = call("POST", "/api/bench", {});
    const b2 = b.json?.rows ? b : call("GET", "/api/bench");
    check("bench runs, 0 false trips", JSON.stringify(b2.json).includes("false_trips") && /"false_trips":\s*0/.test(JSON.stringify(b2.json)), brief(b2));
  },
  async piishield(call) {
    check("3 cases", call("GET", "/api/cases").json?.length === 3);
    const r = call("POST", "/api/run", { text: "My name is Maria Testwood, mail maria.testwood@example.test", system: "You are a support agent." });
    const s = JSON.stringify(r.json);
    check("masks name and email, restores them", r.status === 200 && s.includes("<EMAIL_1>") && s.includes("maria.testwood@example.test"), brief(r));
    const blocked = call("POST", "/api/run", { text: "SSN 123-45-6789", system: "x" });
    check("SSN is blocked", JSON.stringify(blocked.json).includes("block"), brief(blocked));
    const ev = call("POST", "/api/eval", {});
    check("eval gate passes", ev.status === 200 && /"gate[^"]*":\s*(true|"pass")/i.test(JSON.stringify(ev.json)), brief(ev));
  },
  async harness(call) {
    const cases = call("GET", "/api/cases");
    check("cases listed", cases.json?.length >= 3, brief(cases));
    const run = call("POST", "/api/run", { case: "injection" });
    check("injection case runs", run.status === 200, brief(run));
    const ev = call("POST", "/api/eval", {});
    check("eval runs in-process over 60 golden cases", ev.status === 200 && ev.json?.cases === 60, brief(ev));
    const rp = call("POST", "/api/replay", { drift: 60 });
    check("replay runs with drift series", rp.status === 200 && JSON.stringify(rp.json).includes("series"), brief(rp));
  },
  async "repo-brief"(call) {
    const repos = call("GET", "/api/repos");
    const ids = (repos.json || []).map((r) => r.id);
    check("both sample repos listed", ids.includes("claims-api") && ids.includes("agent-portal"), brief(repos));
    const b = call("GET", "/api/brief?id=claims-api");
    const a = b.json?.analysis;
    check("claims-api analyzed as Python", a?.summary?.primary_language === "Python", brief(b));
    check("risky areas + secret surface found", (a?.risky_areas?.length || 0) >= 2 && (a?.secret_surface?.length || 0) >= 1, brief(a));
    check("narrative is a landing brief", (b.json?.narrative || "").startsWith("# Landing brief"), brief(b.json?.narrative || ""));
    const portal = call("GET", "/api/brief?id=agent-portal");
    check("agent-portal analyzed as JavaScript, no tests", portal.json?.analysis?.summary?.primary_language === "JavaScript" && portal.json?.analysis?.tests?.present === false, brief(portal));
    const bad = call("GET", "/api/brief?id=..%2f..");
    check("path traversal rejected", bad.status === 404, brief(bad));
  },
  async "scope-shaper"(call) {
    const samples = call("GET", "/api/samples");
    check("samples listed", (samples.json || []).length >= 2, brief(samples));
    const vague = call("GET", "/api/scope?id=chatbot-poc");
    const g = vague.json?.gaps || [];
    check("vague ask: gap finder flags missing dimensions", vague.status === 200 && g.filter((x) => x.status !== "addressed").length >= 5, brief(vague).slice(0, 200));
    const posted = call("POST", "/api/scope", { text: "We want to build an integration with their CRM. Assuming they provide API access. Risk: timeline is unclear." });
    const pj = JSON.stringify(posted.json);
    check("paste-your-own notes scoped", posted.status === 200 && /deliverable/i.test(pj) && /question|gap/i.test(pj), brief(posted).slice(0, 200));
    const bad = call("POST", "/api/scope", "not json");
    check("bad JSON -> 400", bad.status === 400, brief(bad));
    const trav = call("GET", "/api/scope?id=..%2f..");
    check("path traversal rejected", trav.status === 404, brief(trav));
  },
  async "data-profiler"(call) {
    const ds = call("GET", "/api/datasets");
    check("datasets listed", (ds.json || []).some((d) => d.id === "customers.csv"), brief(ds));
    const prof = call("GET", "/api/profile?id=customers.csv");
    const p = prof.json?.profile;
    const kinds = JSON.stringify(p?.sensitive || p || "");
    check("customers.csv profiled", prof.status === 200 && (p?.columns?.length || p?.schema?.length || 0) > 3, brief(prof).slice(0, 200));
    check("PII columns flagged (email, ssn)", /email/.test(kinds) && /ssn/.test(kinds), brief(kinds).slice(0, 200));
    const raw = JSON.stringify(prof.json);
    check("no raw SSN/email values leaked", !/\b\d{3}-\d{2}-\d{4}\b/.test(raw) && !/@example\.test/.test(raw), "leak check");
    const posted = call("POST", "/api/profile", { text: "a,b\n1,x\n2,y\n", format: "csv" });
    check("paste-your-own CSV works", posted.status === 200, brief(posted).slice(0, 150));
    const bad = call("GET", "/api/profile?id=..%2f..");
    check("path traversal rejected", bad.status === 404, brief(bad));
  },
  async "status-rollup"(call) {
    const eng = call("GET", "/api/engagements");
    check("engagements listed", (eng.json || []).length >= 3, brief(eng));
    const rollup = call("GET", "/api/rollup");
    const s = JSON.stringify(rollup.json);
    check("portfolio rollup computed (RAG)", rollup.status === 200 && /red|green|yellow/i.test(s), brief(rollup));
    const internal = call("GET", "/api/internal");
    check("internal summary is markdown", internal.status === 200 && (internal.json?.markdown || "").length > 50, brief(internal));
    const cust = call("GET", "/api/customer?id=initech-chatbot");
    const md = (cust.json?.markdown || "").toLowerCase();
    check("customer update returned", cust.status === 200 && md.length > 20, brief(cust));
    check("customer update excludes internal notes", !md.includes("exec sponsor") && !md.includes("do not share") && !md.includes("margin"), brief(md.slice(0, 200)));
    const bad = call("GET", "/api/customer?id=..%2f..");
    check("unknown/traversal engagement rejected", bad.status === 404, brief(bad));
  },
  async "compliance-review"(call) {
    const prs = call("GET", "/api/prs");
    check("2 sample PRs", prs.json?.length === 2, brief(prs));
    const bad = call("POST", "/api/review", { id: "bad_pr_patch.diff", llm: "mock" });
    const failed = (bad.json?.checks || []).filter((c) => c.status === "fail").map((c) => c.rule);
    check("bad PR fails R3, R4, R6", ["R3", "R4", "R6"].every((r) => failed.includes(r)) && failed.length === 3, brief(failed));
    const good = call("POST", "/api/review", { id: "good_pr_patch.diff", llm: "mock" });
    check("good PR passes", good.json?.verdict === "pass", brief({ v: good.json?.verdict, s: good.status }));
    // A "GitHub" PR, as the worker would hand it over after fetching from the API.
    const diff = readFileSync(new URL("../../compliance-review-skill/demo/bad_pr_patch.diff", dist), "utf8");
    const gh = JSON.stringify({ meta: { title: "Raise threshold", body: "no eval", html_url: "https://github.com/tkc410/compliance-review-skill/pull/1", state: "open", user: { login: "tkc410" } },
                                diff: diff.slice(diff.indexOf("diff --git")), repo: "tkc410/compliance-review-skill", number: 1 });
    const remote = call("POST", "/api/review", { url: "https://github.com/tkc410/compliance-review-skill/pull/1", llm: "mock" }, gh);
    check("PR link path reviews the fetched diff", remote.status === 200 && remote.json?._pr?.url?.includes("/pull/1"), brief(remote));
    const nope = call("POST", "/api/review", { url: "x", llm: "mock" }, JSON.stringify({ meta: {}, diff: "diff --git a/zz b/zz\n--- a/zz\n+++ b/zz\n@@ -1 +1 @@\n-a\n+b\n", repo: "o/r", number: 2 }));
    check("a PR that does not apply gets a clear 422", nope.status === 422, brief(nope));
  },
};

const only = process.argv[2];
for (const [slug, fn] of Object.entries(suites)) {
  if (only && slug !== only) continue;
  console.log(slug);
  const t0 = Date.now();
  try { await fn(await bootDemo(slug)); } catch (e) { failures++; console.log(`  FAIL crashed: ${String(e).slice(-600)}`); }
  console.log(`  (${((Date.now() - t0) / 1000).toFixed(1)} s)`);
}
console.log(failures ? `${failures} check(s) failed` : "all checks passed");
process.exit(failures ? 1 : 0);
