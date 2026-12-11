// Loaded before a demo's own app.js. Its fetch('/api/...') calls are answered by Python running in a
// Web Worker (Pyodide). Nothing is sent to a server: the demo runs entirely in this browser tab.
(() => {
  const demo = document.currentScript.dataset.demo;
  const worker = new Worker("/shared/pyworker.mjs", { type: "module" });
  const pending = new Map();
  let seq = 0;

  const bar = document.createElement("div");
  bar.id = "pyhub-bar";
  bar.setAttribute("role", "status");
  bar.innerHTML = '<a href="/">← all demos</a><span class="pyhub-msg">Starting Python in your browser…</span>';
  const css = document.createElement("style");
  css.textContent = `#pyhub-bar{position:fixed;right:14px;bottom:14px;z-index:9999;display:flex;gap:10px;align-items:center;
    font:12px/1.3 ui-sans-serif,system-ui,sans-serif;padding:8px 12px;border-radius:999px;background:#111827;color:#e5e7eb;
    box-shadow:0 4px 16px rgba(0,0,0,.25);border:1px solid #374151}#pyhub-bar a{color:#93c5fd;text-decoration:none}
    #pyhub-bar.busy .pyhub-msg::before{content:"";display:inline-block;width:8px;height:8px;margin-right:6px;border-radius:50%;
    background:#fbbf24;animation:pyhub 1s infinite alternate}#pyhub-bar.err{background:#7f1d1d}
    @keyframes pyhub{to{opacity:.2}}@media (prefers-reduced-motion:reduce){#pyhub-bar.busy .pyhub-msg::before{animation:none}}`;
  document.head.appendChild(css);
  const msg = () => bar.querySelector(".pyhub-msg");
  const mount = () => document.body.appendChild(bar);
  document.body ? mount() : document.addEventListener("DOMContentLoaded", mount);
  bar.classList.add("busy");

  worker.onmessage = (e) => {
    const m = e.data;
    if (m.type === "status") {
      if (m.error) { bar.className = "err"; msg().textContent = "Python failed to start: " + m.error; return; }
      if (m.ready) { bar.className = ""; msg().textContent = `Running in your browser · Python ready in ${(m.ms / 1000).toFixed(1)} s`; return; }
      msg().textContent = m.text;
      return;
    }
    const done = pending.get(m.id);
    pending.delete(m.id);
    if (!pending.size && !bar.classList.contains("err") && msg().textContent.startsWith("Working")) msg().textContent = "Running in your browser";
    done?.(new Response(m.body, { status: m.status, headers: { "Content-Type": m.ctype } }));
  };
  worker.postMessage({ type: "init", demo });

  const realFetch = window.fetch.bind(window);
  window.fetch = (input, init = {}) => {
    const url = new URL(typeof input === "string" ? input : input.url, location.href);
    if (url.origin !== location.origin || !url.pathname.startsWith("/api/")) return realFetch(input, init);
    const id = ++seq;
    if (bar.className === "") msg().textContent = "Working…";
    return new Promise((resolve) => {
      pending.set(id, resolve);
      worker.postMessage({ id, method: (init.method || "GET").toUpperCase(), path: url.pathname + url.search,
                           body: typeof init.body === "string" ? init.body : "" });
    });
  };
})();
