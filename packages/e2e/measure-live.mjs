// Live measurement for REQ-036/037/038 against the running stand (3080/8088). Not part of the suite.
import { chromium } from "@playwright/test";
const WEB = "http://127.0.0.1:3080", MCP = 8088, N = 5;
// @implements REQ-213 — direct and browser MCP calls use the same project identity.
const projectHeaders = { "X-Project-Key": "se" };
const views = ["diagram", "pipeline", "agents", "observability", "timeline", "trace", "runs", "incident"];
const med = (a) => [...a].sort((x, y) => x - y)[Math.floor(a.length / 2)];
const p95 = (a) => [...a].sort((x, y) => x - y)[Math.min(a.length - 1, Math.ceil(a.length * 0.95) - 1)];
async function call(name, args = {}) {
  const t = performance.now();
  const r = await fetch(`http://127.0.0.1:${MCP}/mcp`, { method: "POST",
    headers: { "content-type": "application/json", ...projectHeaders, accept: "application/json, text/event-stream" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name, arguments: args } }) });
  const txt = await r.text();
  return { ms: performance.now() - t, ok: r.ok && !/"isError":\s*true/.test(txt), txt };
}
const browser = await chromium.launch();
const out = { sections: {}, direct: {} };
for (const view of views) {
  const ms = [], lae = [], rm = [], fails = [];
  for (let i = 0; i < N + 1; i++) { // first iteration = warm-up, discarded
    const ctx = await browser.newContext({ extraHTTPHeaders: projectHeaders }); const page = await ctx.newPage();
    let la = 0, rmc = 0;
    page.on("request", (r) => { if (r.method() === "POST" && /mcp/i.test(r.url())) {
      const b = r.postData() || ""; if (b.includes("list_all_elements")) la++; if (b.includes("run_metrics")) rmc++; } });
    await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${MCP};localStorage.setItem("specEditor.viewMode","${view}");`);
    const t = performance.now();
    await page.goto(WEB, { waitUntil: "load" });
    try { await page.locator(`[data-testid="view-${view}"]`).first().waitFor({ state: "visible", timeout: 20000 });
      if (i > 0) { ms.push(performance.now() - t); lae.push(la); rm.push(rmc); } }
    catch { if (i > 0) fails.push(i); }
    await page.waitForTimeout(1500); await ctx.close();
  }
  out.sections[view] = ms.length ? { median: Math.round(med(ms)), p95: Math.round(p95(ms)), all: ms.map(Math.round),
    list_all_elements: lae, run_metrics: rm, fails } : { fails };
}
for (const n of ["run_metrics", "delivery_status"]) {
  await call(n); const t = [], bad = [];
  for (let i = 0; i < 10; i++) { const r = await call(n); t.push(r.ms); if (!r.ok) bad.push(r.txt.slice(0, 120)); }
  out.direct[n] = { median: Math.round(med(t)), p95: Math.round(p95(t)), errors: bad.length, bad: bad.slice(0, 1) };
}
console.log(JSON.stringify(out, null, 1));
await browser.close();
