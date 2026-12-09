// Atlas UI/UX QA explorer: opens the Atlas view, inventories clickable controls, clicks each (safe ones),
// records console/page errors, duplicates in the toolbar rows, layout widths with/without the inspector,
// and saves screenshots. Usage: node atlas_qa.mjs <baseUrl> <outDir>
import { chromium } from "@playwright/test";
import fs from "node:fs";
const [base, out] = process.argv.slice(2); fs.mkdirSync(out, { recursive: true });
// @implements REQ-213 — browser MCP calls carry the project's key.
const b = await chromium.launch(); const p = await b.newPage({ extraHTTPHeaders: { "X-Project-Key": "se" } }); await p.setViewportSize({ width: 1440, height: 900 });
const errs = []; p.on("pageerror", e => errs.push("pageerror: " + e.message.slice(0, 200))); p.on("console", m => { if (m.type() === "error") errs.push("console: " + m.text().slice(0, 200)); });
const shot = async (n) => p.screenshot({ path: `${out}/${n}.png` });
const report = { steps: [], errors: errs };
const log = (s, extra = {}) => { report.steps.push({ s, ...extra }); fs.writeFileSync(`${out}/report.json`, JSON.stringify(report, null, 1)); };
const safe = async (name, fn) => { try { return await fn(); } catch (e) { log(`FAILED:${name}`, { error: String(e).slice(0, 300) }); return null; } };
await p.goto(`${base}/?time=design&media=image&view=atlas`, { waitUntil: "load", timeout: 60000 }); await p.waitForTimeout(8000);
await shot("01-atlas-initial");
// Toolbar rows: measure the header stack above the canvas
const rows = await safe('layout-initial', () => p.evaluate(() => {
  const c = document.querySelector('[data-testid="canvas"]'); const cr = c ? c.getBoundingClientRect() : null;
  const main = document.querySelector('main, .content, .view-root') || document.body;
  const above = [...document.querySelectorAll('button, input, [role="button"], a')].filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && cr && r.bottom <= cr.top + 1 && r.left > 260; }).map(e => ({ t: (e.innerText || e.getAttribute('aria-label') || e.getAttribute('placeholder') || '').trim().slice(0, 30), y: Math.round(e.getBoundingClientRect().top) }));
  const ys = [...new Set(above.map(a => a.y))].sort((a, b) => a - b);
  const dups = Object.entries(above.reduce((m, a) => { if (a.t) m[a.t] = (m[a.t] || 0) + 1; return m; }, {})).filter(([, n]) => n > 1);
  return { canvasTop: cr ? Math.round(cr.top) : null, canvasW: cr ? Math.round(cr.width) : null, rowsAboveCanvas: ys.length, rowYs: ys, controlsAbove: above.map(a => a.t).filter(Boolean), duplicates: dups, viewport: window.innerWidth };
}));
log("layout-initial", rows);
// Inspector close -> canvas width
const closeBtn = p.locator('button[aria-label*="lose" i], button:has-text("×"), [data-testid*="inspector"] button').first();
if (await closeBtn.count()) { await closeBtn.click().catch(() => {}); await p.waitForTimeout(1500); await shot("02-inspector-closed"); const w = await p.evaluate(() => { const c = document.querySelector('[data-testid="canvas"]'); const r = c ? c.getBoundingClientRect() : {width:0,right:0}; return { canvasW: Math.round(r.width), canvasRight: Math.round(r.right), viewport: window.innerWidth }; }); log("inspector-closed", w); }
// Click every visible button in the main area (not the tree, not destructive ones) and record results
const skip = /delete|remove|\u0443\u0434\u0430\u043b|report bug|new element|create element|connect elements|run$/i;
const buttons = await p.locator('button:visible').all();
let i = 0;
for (const btn of buttons.slice(0, 60)) {
  const t = ((await btn.innerText().catch(() => "")) || (await btn.getAttribute("aria-label").catch(() => "")) || "").trim().slice(0, 40);
  const box = await btn.boundingBox().catch(() => null); if (!box || box.x < 260 || skip.test(t)) continue;
  const before = errs.length; await btn.click({ timeout: 3000 }).catch(e => errs.push(`click-fail[${t}]: ${String(e).slice(0, 80)}`)); await p.waitForTimeout(700);
  const dialog = await p.locator('dialog[open], [role="dialog"], [role="menu"]').count();
  log(`click:${t || "(icon)"}`, { newErrors: errs.length - before, dialogOrMenu: dialog });
  if (dialog) { await p.keyboard.press("Escape").catch(() => {}); await p.waitForTimeout(300); }
  if (++i % 8 === 0) await shot(`03-after-clicks-${i}`);
}
await shot("04-after-all-clicks");
// Tile switching + Back
await p.goto(`${base}/?time=design&media=image&view=trace`, { waitUntil: "load", timeout: 60000 }); await p.waitForTimeout(5000); await shot("05-trace-tile");
log("trace-tile", { hasCanvas: await p.getByTestId("canvas").count(), url: p.url(), title: await p.locator("h1,h2").first().innerText().catch(() => "") });
await p.goBack().catch(() => {}); await p.waitForTimeout(3000); log("back", { url: p.url(), hasCanvas: await p.getByTestId("canvas").count() });
// Narrow viewport
await p.setViewportSize({ width: 1100, height: 800 }); await p.goto(`${base}/?time=design&media=image&view=atlas`, { waitUntil: "load", timeout: 60000 }); await p.waitForTimeout(6000); await shot("06-atlas-1100");
log("layout-1100", await p.evaluate(() => { const c = document.querySelector('[data-testid="canvas"]'); const r = c ? c.getBoundingClientRect() : null; return { canvasTop: r && Math.round(r.top), canvasW: r && Math.round(r.width), scrollW: document.documentElement.scrollWidth, viewport: window.innerWidth }; }));
fs.writeFileSync(`${out}/report.json`, JSON.stringify(report, null, 1)); console.log(JSON.stringify(report.steps.slice(0, 4), null, 0).slice(0, 1500)); console.log("errors:", errs.length, errs.slice(0, 6).join(" | "));
await b.close();
