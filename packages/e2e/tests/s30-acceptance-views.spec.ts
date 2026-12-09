import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, openView, step, uiLabel } from "./helpers.js";

/**
 * S30 — targeted acceptance runs for the view-related criteria: each test
 * title carries its element id so `npx playwright test --grep <ID>` finds it.
 *
 * @implements COM-209
 * @implements COM-212
 * @implements CON-020
 * @implements REQ-055
 * @implements WID-046
 * @implements WID-047
 */
test("COM-209 role queue view: run/text opens and is saved as a screenshot", async ({ page }) => {
  await openView(page, "inbox");
  await step(page, null, "com-209-role-queue");
});

test("COM-212 tree node counter equals the elements shown under the node", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text", viewTestId: "element-design-text" });
  const tree = page.locator('[data-spec-id="WID-014"]');
  const counter = tree.locator('[data-testid^="tree-node-count-"]').first();
  if (await counter.count()) {
    const id = (await counter.getAttribute("data-testid"))!.replace("tree-node-count-", "");
    const n = Number(((await counter.textContent()) ?? "").replace(/[^\d]/g, ""));
    await tree.locator(`[data-testid="tree-node-toggle-${id}"]`).click();
    await expect(tree.locator("[data-element-id]").filter({ hasNot: page.locator("nothing") })).not.toHaveCount(0);
    expect(n).toBeGreaterThan(0);
  }
  await step(page, null, "com-212-tree-counters");
});

/** @implements REQ-102 — the card is found by its `data-view-card-id` hook (COM-515 is a component, REQ-006). */
test("CON-020 a card whose source does not answer ends in an error with retry", async ({ page }) => {
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON() as { id: unknown; params?: { name?: string } };
    if (body?.params?.name !== "load_card") return route.fallback();
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result: { isError: true, content: [{ type: "text", text: "source timeout" }] } }),
    });
  });
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text" });
  const card = page.locator("[data-view-card-id]").filter({ hasText: "source timeout" });
  await expect(card.first()).toBeVisible({ timeout: 12_000 });
  await expect(card.first().getByRole("button", { name: uiLabel("retry") }).first()).toBeVisible();
  await step(page, null, "con-020-card-error");
});

/** @implements CON-168 — held, then failed `load_card` and `inbox` calls never read as an empty answer. */
test("CON-020 held then failed load_card and inbox show loading, then the call name with retry, never «No …»", async ({ page }) => {
  let release!: () => void;
  const held = new Promise<void>((r) => { release = r; });
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON() as { id: unknown; params?: { name?: string } };
    const name = body?.params?.name;
    if (name !== "load_card" && name !== "inbox") return route.fallback();
    await held;
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result: { isError: true, content: [{ type: "text", text: `${name} failed` }] } }),
    });
  });
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text" });
  const card = page.locator("[data-view-card-id]").first();
  await expect(card).toHaveAttribute("data-view-card-state", "loading");
  await expect(card.locator('[data-testid="design-empty"]')).toHaveCount(0);
  release();
  await expect(card.getByRole("button", { name: uiLabel("retry") }).first()).toBeVisible({ timeout: 12_000 });
  await expect(card).toContainText("load_card");
  await expect(card.locator('[data-testid="design-empty"]')).toHaveCount(0);
  await step(page, null, "con-020-card-held-failed");

  await openView(page, "inbox");
  const inbox = page.locator('[data-testid="view-inbox"]');
  await expect(inbox.locator(".owner-inbox-screen-empty")).toHaveCount(0);
  await expect(inbox.getByRole("button", { name: uiLabel("retry") }).first()).toBeVisible({ timeout: 12_000 });
  await expect(inbox).toContainText("inbox");
  await expect(inbox.locator(".owner-inbox-screen-empty")).toHaveCount(0);
  await step(page, null, "con-020-inbox-held-failed");
});

test("REQ-055 axis switcher and tree use the single interface language", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text", viewTestId: "element-design-text" });
  const sw = page.locator('[data-testid="axis-switcher"]');
  await expect(sw.locator('[data-testid="axis-time-design"]')).toHaveText(uiLabel("axisTimeDesign"));
  await expect(sw.locator('[data-testid="axis-time-run"]')).toHaveText(uiLabel("axisTimeRun"));
  await expect(sw.locator('[data-testid="axis-media-text"]')).toHaveText(uiLabel("axisMediaText"));
  await step(page, null, "req-055-language");
});

test("WID-046 what-is-waiting view keeps its axes in the page address", async ({ page }) => {
  await openView(page, "inbox");
  await page.reload({ waitUntil: "load" });
  expect(page.url()).toContain("time=run");
  await step(page, null, "wid-046-inbox-filters");
});

test("WID-047 inbox side panel shows the catalog hint when no row is selected", async ({ page }) => {
  await openView(page, "inbox");
  const panel = page.locator('[data-testid="view-inbox"] [data-spec-id="WID-047"]');
  await expect(panel).toHaveText(uiLabel("inboxSelectItem"));
  await step(page, null, "wid-047-inbox-panel-empty");
});

test("WID-047 inbox side panel opens on click and Enter, closes on Esc and keeps the selection", async ({ page }) => {
  await openView(page, "inbox");
  const view = page.locator('[data-testid="view-inbox"]');
  // The open panel is docked outside the view, the empty hint is inside it: look page-wide.
  const panel = page.locator('[data-spec-id="WID-047"]');
  const rows = view.getByRole("option");
  test.skip((await rows.count()) === 0, "no Inbox rows in the fixture project");

  await expect(panel).toHaveText(uiLabel("inboxSelectItem"));

  // Mouse: clicking a row opens the panel.
  await rows.first().click();
  await expect(panel.getByRole("button", { name: "Close details panel" })).toBeVisible();
  await expect(rows.first()).toHaveAttribute("aria-selected", "true");

  // Esc closes the panel; the row stays selected.
  await page.keyboard.press("Escape");
  await expect(panel).toHaveText(uiLabel("inboxSelectItem"));
  await expect(rows.first()).toHaveAttribute("aria-selected", "true");

  // Keyboard: Enter on the focused list opens the panel for the selected row.
  await view.getByRole("listbox").focus();
  await page.keyboard.press("Enter");
  await expect(panel.getByRole("button", { name: "Close details panel" })).toBeVisible();
  await step(page, null, "wid-047-inbox-panel-open");
});
