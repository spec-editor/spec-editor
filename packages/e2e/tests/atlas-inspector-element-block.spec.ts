import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpHeaders, openElementViewByUrl, readPorts } from "./helpers.js";

/**
 * Atlas inspector element block, empty Connections state, stereotype line and floating controls.
 *
 * @implements REQ-181
 * @implements REQ-290
 * @implements REQ-291
 */
async function openAtlas(page: Page) {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
  return page.getByRole("complementary", { name: "Selection inspector" });
}

async function select(page: Page, id: string) {
  const input = page.locator("input[data-atlas-omnibox]");
  await input.fill("");
  await input.pressSequentially(id);
  await page.locator(".search-results button").filter({ hasText: id }).first().click();
  const inspector = page.getByRole("complementary", { name: "Selection inspector" });
  await expect(inspector.locator(".selected-id")).toHaveText(id, { timeout: 15_000 });
  return inspector;
}

async function shot(page: Page, name: string) {
  const path = test.info().outputPath(`${name}.png`);
  await page.screenshot({ path, fullPage: true });
  await test.info().attach(name, { path, contentType: "image/png" });
}

test("Inspector element block: id and type on one line, 16-18px title clamped to 3 lines, status apart from tags @atlas-inspector-element-block", async ({ page }) => {
  test.setTimeout(180_000);
  await openAtlas(page);
  const inspector = await select(page, "MOD-1");
  const m = await inspector.evaluate((root) => {
    const meta = root.querySelector('[data-testid="inspector-meta"]') as HTMLElement;
    const title = root.querySelector(".inspector-title") as HTMLElement;
    const status = root.querySelector('[data-testid="inspector-status"]') as HTMLElement;
    const cs = getComputedStyle(title);
    const line = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.3;
    const tags = root.querySelector(".chips");
    return {
      metaLines: Math.round(meta.getBoundingClientRect().height / (parseFloat(getComputedStyle(meta).lineHeight) || parseFloat(getComputedStyle(meta).fontSize) * 1.3)),
      fontSize: parseFloat(cs.fontSize),
      titleLines: Math.round(title.getBoundingClientRect().height / line),
      statusInsideTags: !!tags && tags.contains(status),
    };
  });
  expect(m.metaLines).toBe(1);
  expect(m.fontSize).toBeGreaterThanOrEqual(16);
  expect(m.fontSize).toBeLessThanOrEqual(18);
  expect(m.titleLines).toBeLessThanOrEqual(3);
  expect(m.statusInsideTags).toBe(false);
  await shot(page, "inspector-element-block");
});

test("Inspector Connections tab: one empty-state line without connections, controls with connections @atlas-inspector-empty-connections", async ({ page }) => {
  test.setTimeout(240_000);
  await openAtlas(page);
  const base = `http://127.0.0.1:${readPorts().mcpPort}/api/model`;
  const snapshot = (await (await fetch(`${base}/snapshot`, { headers: mcpHeaders() })).json()) as { elements: Array<{ id: string }> };
  const ids = snapshot.elements.map((e) => e.id);
  const candidates = ["SRC-BP-001", "MOD-1", ...ids.filter((i) => i !== "MOD-1" && i !== "SRC-BP-001")].slice(0, 60);
  let empty = "", full = "";
  for (const id of candidates) {
    const inspector = await select(page, id);
    const label = (await inspector.getByRole("tab", { name: /^Connections/ }).textContent()) ?? "";
    const n = Number(/\((\d+)\)/.exec(label)?.[1] ?? "-1");
    if (n === 0 && !empty) empty = id;
    if (n > 0 && !full) full = id;
    if (empty && full) break;
  }
  expect(empty, "fixture has an element with 0 connections").not.toBe("");
  expect(full, "fixture has an element with connections").not.toBe("");

  let inspector = await select(page, empty);
  await inspector.getByRole("tab", { name: /^Connections/ }).click();
  await expect(inspector.getByTestId("connections-empty")).toHaveCount(1);
  await expect(inspector.getByTestId("connections-empty")).toContainText("No connections");
  await expect(inspector.getByRole("button", { name: /^(All|→ Out|← In)/ })).toHaveCount(0);
  await expect(inspector.getByRole("textbox", { name: "Find a connection" })).toHaveCount(0);
  await expect(inspector.getByRole("combobox")).toHaveCount(0);
  await expect(inspector.getByText(/\d+ records/)).toHaveCount(0);
  await shot(page, "inspector-connections-empty");

  inspector = await select(page, full);
  await inspector.getByRole("tab", { name: /^Connections/ }).click();
  await expect(inspector.getByTestId("connections-empty")).toHaveCount(0);
  await expect(inspector.getByRole("textbox", { name: "Find a connection" })).toBeVisible();
  await expect(inspector.getByRole("button", { name: /^All \d+/ })).toBeVisible();
  await expect(inspector.getByText(/\d+ records/).first()).toBeVisible();
  await shot(page, "inspector-connections-filled");
});

test("Inspector of a source shows no wrong type line and no floating control covers the content @atlas-inspector-stereotype", async ({ page }) => {
  test.setTimeout(180_000);
  await openAtlas(page);
  const inspector = await select(page, "SRC-BP-001");
  for (const tab of ["Connections", "Content"]) {
    await inspector.getByRole("tab", { name: new RegExp(`^${tab}`) }).click();
    const line = inspector.locator(".mapping-description");
    if (tab === "Connections" && (await line.count())) {
      const text = (await line.first().textContent()) ?? "";
      const type = ((await inspector.getByTestId("inspector-meta").textContent()) ?? "").split("·")[1]?.trim() ?? "";
      // the line stays on the Connections tab only when it names the element's own type; otherwise it moves to Content
      expect(text, `${tab}: stereotype line matches the type "${type}"`).toContain(type);
    }
    const covered = await inspector.evaluate((root) => {
      const box = root.getBoundingClientRect();
      const bad: string[] = [];
      root.querySelectorAll("button, input, select, a, p, h2, h3").forEach((el) => {
        const r = el.getBoundingClientRect();
        if (r.width === 0 || r.height === 0 || r.bottom < box.top || r.top > box.bottom) return;
        const x = Math.min(Math.max(r.left + r.width / 2, box.left + 1), box.right - 1);
        const y = Math.min(Math.max(r.top + r.height / 2, box.top + 1), box.bottom - 1);
        if (y < r.top || y > r.bottom) return;
        const hit = document.elementFromPoint(x, y);
        if (hit && !root.contains(hit)) bad.push(`${el.tagName}:${(el.textContent ?? "").slice(0, 30)} covered by ${hit.tagName}.${hit.className}`);
      });
      return bad;
    });
    expect(covered, `${tab}: nothing outside the inspector covers its content`).toEqual([]);
    await shot(page, `inspector-stereotype-${tab.toLowerCase()}`);
  }
});
