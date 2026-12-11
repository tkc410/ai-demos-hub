# ai-demos-hub

One static site for five open-source AI demos. Each demo's own browser view runs unchanged, and
its Python code runs **in the visitor's browser** through [Pyodide](https://pyodide.org) (CPython
compiled to WebAssembly). No server-side code runs, so it is free to host on Cloudflare (a static-assets-only Worker).

| Path | Repo | Problem |
|---|---|---|
| `/taintguard/` | [tkc410/taintguard](https://github.com/tkc410/taintguard) | Prompt injection |
| `/agentmeter/` | [tkc410/agentmeter](https://github.com/tkc410/agentmeter) | Runaway agents and costs |
| `/piishield/` | [tkc410/piishield](https://github.com/tkc410/piishield) | Private data sent to AI providers |
| `/harness/` | [tkc410/harness-demo](https://github.com/tkc410/harness-demo) | Trusting a multi-agent system |
| `/compliance-review/` | [tkc410/compliance-review-skill](https://github.com/tkc410/compliance-review-skill) | Reviewing AI pipeline changes |

## How it works

```
demo page (the repo's ui/index.html + ui/app.js, unchanged)
  └─ app.js calls fetch('/api/...')
       └─ site/shared/pyshim.js   intercepts /api/ calls, posts them to a Web Worker
            └─ site/shared/pyworker.mjs   loads Pyodide + the demo's source (src.zip)
                 └─ site/shared/adapter.py   drives the repo's ui/server.py Handler in memory
```

`adapter.py` swaps in synchronous stand-ins for things a browser cannot do: `asyncio.run` gets a
small synchronous event loop (the mock models never wait on I/O), threads run inline,
`time.sleep` is a no-op, `python …` subprocesses run in-process, and `git apply` is a pure-Python
patch applier. The demo repos themselves are not modified.

The compliance console's PR-link feature works for **public** PRs: the browser fetches the PR
and its diff from GitHub's anonymous API (60 requests an hour per visitor network) and reviews
it by applying the diff to the repo's bundled sample pipeline. Nothing else leaves the page.

## Build, test, run

Needs Node, Python 3, and the five demo repos checked out next to this one, with a `uv sync`
venv in `../harness-demo` (to vendor the pure-Python `pyyaml` and `rich`).

```
npm install          # pyodide + wrangler
npm test             # build dist/, then boot every demo in Pyodide under Node and check its key calls
npm run dev          # build, then serve on http://127.0.0.1:8787 with the production headers
npm run deploy       # build, test, then deploy to Cloudflare (workers.dev)
```

`dist/` is built from each repo's **committed HEAD**, so the site matches GitHub. Commit (and
push) demo changes first, then rebuild and redeploy.

## Hosting and cost

`wrangler.jsonc` defines an assets-only Worker (`ai-demos`) on the account's free `workers.dev`
subdomain. Requests for static assets are free and unlimited on the free plan, and there is no compute
to pay for or abuse. Security headers, including a strict CSP that allows only `wasm-unsafe-eval`
and `api.github.com`, are in `site/_headers`. The first visit downloads about 12 MB (Pyodide),
cached for a year.

## License

MIT. Pyodide is MPL-2.0 and is served unmodified from `/pyodide/`.
