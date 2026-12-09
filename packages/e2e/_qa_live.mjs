// Operator QA of the embedded Atlas on the live stand (read-only clicks). Usage: node atlas_qa_live.mjs <base> <outDir>
import { chromium } from "@playwright/test";
import fs from "node:fs";
const [BASE, OUT] = process.argv.slice(2); fs.mkdirSync(OUT, { recursive: true });
// @implements REQ-213 — browser MCP calls carry the project's key.
const b = await chromium.launch(); const p = await b.newPage({ extraHTTPHeaders: { "X-Project-Key": "se" } }); await p.setViewportSize({ width: 1440, height: 900 });
const errs = []; p.on("pageerror", e => errs.push("pageerror: " + e.message.slice(0, 200))); p.on("console", m => { if (m.type() === "error") errs.push("console: " + m.text().slice(0, 200)); });
const steps = []; const save = () => fs.writeFileSync(`${OUT}/report.json`, JSON.stringify({ steps, errors: errs }, null, 1));
const log = (s, x = {}) => { steps.push({ s, ...x }); save(); };
const safe = async (n, f) => { try { return await f(); } catch (e) { log("FAILED:" + n, { e: String(e).slice(0, 200) }); } };
const shot = n => p.screenshot({ path: `${OUT}/${n}.png` }).catch(() => {});
const waitCanvas = async () => { for (let i = 0; i < 40; i++) { if (await p.getByTestId("canvas").count()) return true; await p.waitForTimeout(1500); } return false; };
const layout = () => p.evaluate(() => {
  const c = document.querySelector('[data-testid="canvas"]'); const cr = c ? c.getBoundingClientRect() : null;
  const vis = e => { const r = e.getBoundingClientRect(); const st = getComputedStyle(e); return r.width > 0 && r.height > 0 && st.visibility !== "hidden" && st.display !== "none"; };
  const ctl = [...document.querySelectorAll("button,input,select,[role=button]")].filter(e => vis(e) && e.getBoundingClientRect().left > 262 && (!cr || e.getBoundingClientRect().bottom <= cr.top + 2));
  const items = ctl.map(e => ({ t: (e.innerText || e.getAttribute("aria-label") || e.getAttribute("placeholder") || e.getAttribute("title") || "").trim().replace(/\s+/g, " ").slice(0, 26), y: Math.round(e.getBoundingClientRect().top / 4) * 4 }));
  const rows = {}; items.forEach(i => { (rows[i.y] = rows[i.y] || []).push(i.t || "(icon)"); });
  const cnt = {}; items.forEach(i => { if (i.t) cnt[i.t] = (cnt[i.t] || 0) + 1; });
  const insp = [...document.querySelectorAll("aside,[class*=inspector],[class*=Inspector]")].filter(vis).map(e => e.getBoundingClientRect()).sort((a, b) => b.width - a.width)[0];
  const hidden = insp ? items.length && ctl.filter(e => { const r = e.getBoundingClientRect(); return r.right > insp.left && r.left < insp.right && r.top < insp.bottom && r.bottom > insp.top; }).map(e => (e.innerText || e.getAttribute("aria-label") || "").trim().slice(0, 20)) : [];
  return { canvasTop: cr && Math.round(cr.top), canvasLeft: cr && Math.round(cr.left), canvasRight: cr && Math.round(cr.right), canvasW: cr && Math.round(cr.width), vw: innerWidth, scrollW: document.documentElement.scrollWidth, rows: Object.entries(rows).map(([y, t]) => `${y}: ${t.join(" · ")}`), duplicates: Object.entries(cnt).filter(([, n]) => n > 1), inspector: insp && { left: Math.round(insp.left), w: Math.round(insp.width) }, controlsUnderInspector: hidden };
});
await p.goto(`${BASE}/?time=design&media=image&view=atlas`, { waitUntil: "load", timeout: 60000 });
log("canvas-rendered", { ok: await waitCanvas() }); await p.waitForTimeout(2500); await shot("01-atlas-overview");
log("layout-1440-light", await layout());
// inspector: select an aspect node to open it, then close it
await safe("select-node", async () => { const n = p.getByTestId("canvas").locator(".react-flow__node").first(); await n.click(); await p.waitForTimeout(1200); await shot("02-node-selected"); log("node-selected", await layout()); });
await safe("close-inspector", async () => { const c = p.locator('button[aria-label*="lose" i]').filter({ hasNotText: "" }).last(); const any = await p.locator('button[aria-label*="lose" i], button:has-text("✕"), button:has-text("×")').count(); log("close-buttons", { count: any }); await p.locator('button[aria-label*="lose" i], button:has-text("✕"), button:has-text("×")').last().click(); await p.waitForTimeout(1200); await shot("03-inspector-closed"); log("inspector-closed", await layout()); });
// buttons above the canvas (read-only)
const skip = /create element|connect elements|new element|report bug|^run$|conversation|delete|remove|send|microphone|voice|record/i;
const labels = await p.evaluate(() => { const c = document.querySelector('[data-testid="canvas"]'); const top = c ? c.getBoundingClientRect().top : 9999; return [...document.querySelectorAll("button")].filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.left > 262 && r.bottom <= top + 2; }).map(e => (e.innerText || e.getAttribute("aria-label") || "").trim().replace(/\s+/g, " ").slice(0, 30)).filter(Boolean); });
log("buttons-above", { labels });
let k = 0;
for (const t of [...new Set(labels)]) {
  if (skip.test(t)) { log("skip:" + t); continue; }
  await safe("click:" + t, async () => {
    const before = errs.length; const url0 = p.url();
    await p.locator("button", { hasText: t }).first().click({ timeout: 3000 }); await p.waitForTimeout(1500);
    const opened = await p.locator("dialog[open],[role=dialog],[role=menu],[role=listbox],[role=tooltip]").count();
    const txt = (await p.locator("[role=dialog],[role=menu]").first().innerText().catch(() => "")).slice(0, 120).replace(/\n/g, " | ");
    log("click:" + t, { newErrors: errs.length - before, opened, urlChanged: p.url() !== url0, url: p.url().replace(BASE, ""), popup: txt, canvas: await p.getByTestId("canvas").count() });
    await shot(`04-click-${String(++k).padStart(2, "0")}`);
    if (opened) await p.keyboard.press("Escape"); await p.waitForTimeout(400);
    if (p.url() !== url0) { await p.goto(url0, { waitUntil: "load" }); await waitCanvas(); }
  });
}
// tiles
await safe("tile-tracing", async () => { await p.getByRole("button", { name: /^tracing$/i }).first().click(); await p.waitForTimeout(3000); await waitCanvas(); await shot("05-tracing"); log("tile-tracing", { url: p.url().replace(BASE, ""), canvas: await p.getByTestId("canvas").count(), text: (await p.locator("main").first().innerText()).slice(0, 160).replace(/\n/g, " | ") }); });
await safe("back", async () => { await p.goBack(); await p.waitForTimeout(2500); log("back", { url: p.url().replace(BASE, ""), canvas: await p.getByTestId("canvas").count() }); });
// 1100 px and dark theme
await safe("1100", async () => { await p.setViewportSize({ width: 1100, height: 800 }); await p.goto(`${BASE}/?time=design&media=image&view=atlas`, { waitUntil: "load" }); await waitCanvas(); await p.waitForTimeout(2000); await shot("06-atlas-1100"); log("layout-1100", await layout()); });
await safe("dark", async () => { await p.setViewportSize({ width: 1440, height: 900 }); await p.goto(`${BASE}/?time=design&media=image&view=atlas`, { waitUntil: "load" }); await waitCanvas(); await p.locator("button", { hasText: "◐" }).first().click(); await p.waitForTimeout(1500); await shot("07-dark"); log("layout-dark", await layout()); await p.locator("button", { hasText: "◐" }).first().click(); });
log("done", { errors: errs.length }); await b.close();
