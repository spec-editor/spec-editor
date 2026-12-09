import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, readPorts } from "./helpers.js";

/**
 * S59 — page content keeps the standard side padding at every width, and the
 * narrow-layout navigation toggle is a labelled icon button in the toolbar row.
 *
 * @implements COM-2081
 * @implements COM-2082
 */
const MIN_LEFT_PX = 8;
const SIZES = [
  { width: 860, height: 700 },
  { width: 1440, height: 900 },
];

/** Left edge of every visible text-bearing element, button and link inside `scope`. */
async function leftEdges(page: Page, scope: string): Promise<Array<{ what: string; left: number }>> {
  return page.locator(scope).first().evaluate((root) => {
    const out: Array<{ what: string; left: number }> = [];
    const nodes = [root, ...Array.from(root.querySelectorAll("*"))] as HTMLElement[];
    for (const el of nodes) {
      const own = Array.from(el.childNodes).some((n) => n.nodeType === 3 && (n.textContent ?? "").trim() !== "");
      if (!own && !el.matches("button, a, input, select, textarea")) continue;
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0 || getComputedStyle(el).visibility === "hidden") continue;
      out.push({ what: `${el.tagName.toLowerCase()}.${el.className} "${(el.textContent ?? "").trim().slice(0, 30)}"`, left: r.left });
    }
    return out;
  });
}

for (const { width, height } of SIZES) {
  test(`S59 Inbox content keeps the side padding at ${width}x${height} @narrow-content-padding`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    // The matrix tile openView clicks is inside the collapsed drawer at narrow width: open by address.
    const ports = readPorts();
    await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${ports.mcpPort};`);
    await page.goto(`${ports.baseUrl}?time=run&media=text`, { waitUntil: "load" });
    await page.waitForFunction(
      () => (window as unknown as { __specEditor?: { plugins?: { status?: string } } }).__specEditor?.plugins?.status === "ready",
    );
    const drawerToggle = page.locator(".sidebar-drawer-toggle");
    if (await drawerToggle.isVisible()) await drawerToggle.click();
    const inboxTile = page.getByTestId("axis-inbox-tile");
    if (!(await inboxTile.isVisible())) await page.getByTestId("axis-path").click();
    await inboxTile.click();
    await page.locator('[data-testid="view-inbox"]').first().waitFor({ state: "visible", timeout: 20_000 });
    const summary = page.locator('[data-testid="duty-summary-panel"]');
    await expect(summary).toBeVisible();
    const detail = page.locator(".owner-inbox-screen-empty, .owner-inbox-screen-detail-empty, [data-testid=\"view-inbox\"]").first();
    await expect(detail).toBeVisible();
    for (const scope of ['[data-testid="duty-summary-panel"]', '[data-testid="view-inbox"]']) {
      const edges = await leftEdges(page, scope);
      expect(edges.length).toBeGreaterThan(0);
      const bad = edges.filter((e) => e.left < MIN_LEFT_PX);
      expect(bad, `touching the left edge at ${width}px`).toEqual([]);
    }
    await test.info().attach(`inbox-padding-${width}x${height}`, {
      body: await page.screenshot(),
      contentType: "image/png",
    });
  });
}

test("S59 navigation toggle is a labelled icon button in the toolbar row @nav-toggle-icon", async ({ page }) => {
  await page.setViewportSize({ width: 860, height: 700 });
  await openView(page, "diagram");
  const toggle = page.locator(".sidebar-drawer-toggle");
  await expect(toggle).toBeVisible();
  await expect(toggle).toHaveAccessibleName("Open navigation");
  await expect(toggle).toHaveAttribute("title", "Open navigation");
  expect(await toggle.evaluate((el) => !!el.closest(".slim-toolbar"))).toBe(true);

  const box = (await toggle.boundingBox())!;
  const others = page.locator(".slim-toolbar button, .slim-toolbar a, [data-testid=\"pipeline-indicator\"]");
  const count = await others.count();
  for (let i = 0; i < count; i++) {
    const other = others.nth(i);
    if (!(await other.isVisible()) || (await other.evaluate((el) => el.classList.contains("sidebar-drawer-toggle")))) continue;
    const b = (await other.boundingBox())!;
    const apart = box.x + box.width <= b.x + 1 || b.x + b.width <= box.x + 1 || box.y + box.height <= b.y + 1 || b.y + b.height <= box.y + 1;
    expect(apart, `toggle intersects control #${i}`).toBe(true);
  }
  await test.info().attach("nav-toggle-closed-860x700", { body: await page.screenshot(), contentType: "image/png" });

  await toggle.click();
  await expect(page.locator(".sidebar-drawer-toggle")).toHaveAccessibleName("Close navigation");
  await expect(page.locator("#element-navigation")).toBeVisible();
  await test.info().attach("nav-toggle-open-860x700", { body: await page.screenshot(), contentType: "image/png" });
  await page.locator(".sidebar-drawer-toggle").click();
  await expect(page.locator(".sidebar-drawer-toggle")).toHaveAccessibleName("Open navigation");
});
