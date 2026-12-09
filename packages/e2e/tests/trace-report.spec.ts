import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openView, readPorts, step } from "./helpers.js";

/** An in-delivery bug: no accepted analysis yet, nothing derived from it. */
const OPEN_BUG = "SRC-BUG-921";

const WINDOW_BUG = "SRC-BUG-922";

/**
 * Trace report (WID-116): the hierarchical table of design × text (`?view=report`).
 * Given SRC-BUG-1 (released: its derived IMP-1 is confirmed) and the seeded
 * in-delivery bug.
 *
 * @implements CON-121
 */
test("@trace-report-open-defects-filter open defects filter narrows the report @mcp-write-delete", async ({ page }) => {
  const { mcpPort } = readPorts();
  const seeded = await mcpCallTool(mcpPort, "write_element", {
    intent: "create",
    id: OPEN_BUG,
    aspect: "sources",
    element_type: "source",
    title: "Trace report in-delivery bug",
    derived_from: [],
  });
  if (/"status":\s*"error"/.test(seeded)) throw new Error(`seed ${OPEN_BUG} refused: ${seeded}`);
  try {
    await openView(page, "report");
    const report = page.locator('[data-testid="trace-report"]');
    await expect(report).toBeVisible();
    const rows = report.locator('[data-testid="trace-report-row"]');
    const row = (id: string) => report.locator(`[data-testid="trace-report-row"][data-element-id="${id}"]`);
    await expect(row(OPEN_BUG)).toHaveCount(1);
    await expect(row("SRC-BUG-1")).toHaveCount(1);
    const all = await rows.count();
    await step(page, null, "Trace report opened");
    await report.getByLabel("Open defects").check();
    await expect(row("SRC-BUG-1")).toHaveCount(0);
    await expect(row(OPEN_BUG)).toHaveCount(1);
    const shown = await rows.evaluateAll((els) => els.map((el) => el.getAttribute("data-element-id") ?? ""));
    expect(shown.length).toBeLessThan(all);
    expect(shown.filter((id) => !id.startsWith("SRC-BUG-"))).toEqual([]);
    await step(page, null, "Open defects filter applied");
    await row(OPEN_BUG).click();
  } finally {
    await mcpCallTool(mcpPort, "delete_element", { element_id: OPEN_BUG, force: true });
  }
});

/**
 * Window rule: `?window=` only highlights elements changed inside the window.
 *
 * @implements CON-122
 */
test("@trace-report-window window highlights changed elements and hides none @mcp-write-delete", async ({ page }) => {
  const { mcpPort } = readPorts();
  const seeded = await mcpCallTool(mcpPort, "write_element", {
    intent: "create",
    id: WINDOW_BUG,
    aspect: "sources",
    element_type: "source",
    title: "Trace report window bug",
    derived_from: [],
  });
  if (/"status":\s*"error"/.test(seeded)) throw new Error(`seed ${WINDOW_BUG} refused: ${seeded}`);
  try {
    await openView(page, "report");
    const rows = page.locator('[data-testid="trace-report"] [data-testid="trace-report-row"]');
    await expect(rows.first()).toBeVisible();
    const ids = () => rows.evaluateAll((els) => els.map((el) => el.getAttribute("data-element-id") ?? "").sort());
    const before = await ids();
    expect(before).toContain(WINDOW_BUG);
    await page.goto(`${page.url()}${page.url().includes("?") ? "&" : "?"}window=24h`);
    await expect(rows.first()).toBeVisible();
    expect(await ids()).toEqual(before);
    await expect(rows.and(page.locator(`[data-element-id="${WINDOW_BUG}"]`))).toHaveAttribute("data-changed", "true");
    await step(page, null, "Window parameter applied");
  } finally {
    await mcpCallTool(mcpPort, "delete_element", { element_id: WINDOW_BUG, force: true });
  }
});
