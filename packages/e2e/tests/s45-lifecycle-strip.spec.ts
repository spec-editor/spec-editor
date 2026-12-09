import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step, readPorts } from "./helpers.js";

/**
 * S45 — design × dynamic, tab «Delivery» renders no stage strip above the lanes
 * (stages live in the Path tab). Dark-theme screenshot saved as the acceptance artifact.
 *
 * @implements WID-089
 * @implements CON-203
 */
test("S45 no stage strip above the Delivery board, dark theme @lifecycle-strip @delivery-no-stage-strip", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  // The fixture journal holds no plan gate decision, so the element's events are served here.
  const { mcpPort } = readPorts();
  await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${mcpPort};`);
  await page.route("**/mcp", async (route) => {
    let req: { id?: number; params?: { name?: string } };
    try { req = route.request().postDataJSON(); } catch { return route.continue(); }
    if (req.params?.name !== "element_events") return route.continue();
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({
      jsonrpc: "2.0", id: req.id, result: { content: [{ type: "text", text: JSON.stringify({ events: [
        { seq: 1, ts: "2026-10-16T10:00:00Z", kind: "task/done", stage: "analysis", role: "analysis-coordinator", payload: { task_id: "analyze:IMP-1" } },
        { seq: 2, ts: "2026-10-16T10:05:00Z", kind: "task/done", stage: "plan", role: "planner", payload: { task_id: "plan:IMP-1" } },
        { seq: 3, ts: "2026-10-16T10:06:00Z", kind: "gate/decision", payload: { gate: "plan", decision: "approved", by: "owner" } },
      ] }) }] },
    }) });
  });
  await openElementViewByUrl(page, { elementId: "IMP-1", time: "design", media: "dynamic" });
  await page.getByRole("tab", { name: "Delivery" }).or(page.getByRole("button", { name: "Delivery" })).first().click();

  const strip = page.locator('[data-spec-id="WID-089"]');
  await expect(page.getByTestId("delivery-board")).toBeVisible({ timeout: 15_000 });
  await expect(strip).toHaveCount(0);
  await expect(page.locator('[data-testid^="lifecycle-stage-"]')).toHaveCount(0);

  await step(page, null, "lifecycle-strip-dark", { description: "IMP-1, design × dynamic Delivery, dark theme" });
});

test("lifecycle evidence requires a real role-aware run @lifecycle-role-evidence", async ({ page }) => {
  const { mcpPort } = readPorts();
  await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${mcpPort};`);
  await page.route("**/mcp", async (route) => {
    let req: { id?: number; params?: { name?: string } };
    try { req = route.request().postDataJSON(); } catch { return route.continue(); }
    if (req.params?.name === "element_events") {
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({
        jsonrpc: "2.0", id: req.id, result: { content: [{ type: "text", text: JSON.stringify({ events: [
          { seq: 1, ts: "2026-10-16T10:00:00Z", kind: "task/done", payload: { task_id: "analyze-source:SRC-196", role: "analysis-coordinator", skipped: true } },
        ] }) }] },
      }) });
    }
    if (req.params?.name === "load_card") {
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({
        jsonrpc: "2.0", id: req.id, result: { content: [{ type: "text", text: JSON.stringify({
          title: "Source", status: "draft", element_type: "source", content: "Unapproved",
          attributes: {}, acceptance: [], relationships: {},
          own: { plan: null, tasks: [{ task_id: "analyze-source:SRC-196", status: "done", role: "analysis-coordinator" }], verify: [], deploy: null },
        }) }] },
      }) });
    }
    return route.continue();
  });
  await openElementViewByUrl(page, { elementId: "SRC-196", time: "design", media: "dynamic" });
  await page.getByRole("tab", { name: "Delivery" }).or(page.getByRole("button", { name: "Delivery" })).first().click();
  await expect(page.getByTestId("delivery-board")).toBeVisible({ timeout: 15_000 });
  await expect(page.locator('[data-spec-id="WID-089"]')).toHaveCount(0);
  await page.getByRole("tablist", { name: "Media axis" }).getByRole("tab", { name: "Text" }).click();
  await expect(page.getByTestId("design-plan-chip")).toHaveCount(0);
});
