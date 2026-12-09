import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * Design × Graph × Traces shows the requirements traceability of the model
 * (sources, requirements, components, code, tests with links and coverage),
 * follows the URL selection, draws readable level columns and docks no extra shell column.
 *
 * @implements REQ-233
 * @implements REQ-255
 * @implements REQ-256
 * @implements REQ-257
 */

function collectConsoleErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (msg) => { if (msg.type() === "error") errors.push(msg.text()); });
  page.on("pageerror", (err) => errors.push(String(err)));
  return errors;
}

async function openTraces(page: Page, elementId?: string) {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { elementId, time: "design", media: "image", view: "trace" });
  const view = page.getByTestId("view-trace");
  await expect(view.getByTestId("canvas")).toHaveAttribute("data-layout-state", "ready", { timeout: 30_000 });
  const workspace = view.getByTestId("trace-workspace");
  await expect(workspace).toBeVisible({ timeout: 30_000 });
  return workspace;
}

async function shot(page: Page, name: string) {
  const path = test.info().outputPath(`${name}.png`);
  await page.screenshot({ path });
  await test.info().attach(name, { path, contentType: "image/png" });
}

test("traces tile draws requirements traceability with coverage @atlas-traces-requirements", async ({ page }) => {
  test.setTimeout(120_000);
  const consoleErrors = collectConsoleErrors(page);
  const workspace = await openTraces(page, "MOD-1");

  const tile = page.getByTestId("axis-view-trace");
  await tile.click();
  await expect(tile).toHaveAttribute("aria-selected", "true");
  await expect(workspace.getByRole("heading", { name: "Traces", exact: true })).toBeVisible();
  await expect(workspace.locator(".trace-column > header h3")).toHaveText(["Source", "Requirement", "Component", "Code", "Test"]);
  await expect(workspace.getByTestId("trace-score-links")).toHaveText("4 / 5 required links");

  // MOD-1's trace links its source bug, its code artifact and its test case.
  for (const id of ["MOD-1", "SRC-BUG-1", "IMP-1", "TC-1"]) {
    await expect(workspace.getByTestId(`trace-card-${id}`)).toBeVisible({ timeout: 15_000 });
  }
  await workspace.getByTestId("trace-card-MOD-1").locator(".trace-card-main").click();
  const inspector = page.getByRole("complementary", { name: "Selection inspector" });
  await expect(inspector).toContainText("MOD-1");
  await expect(inspector).toContainText("Checkout module");

  // Run-time operation events stay on the Run axis.
  await expect(workspace).not.toContainText(/operation event/i);
  await shot(page, "atlas-traces-requirements");
  expect(consoleErrors).toEqual([]);
});

test("traces view follows the element or aspect in the URL @atlas-traces-selection", async ({ page }) => {
  test.setTimeout(120_000);
  const consoleErrors = collectConsoleErrors(page);

  const source = await openTraces(page, "SRC-BUG-1");
  await expect(source.locator(".investigation-title")).toContainText("SRC-BUG-1");
  await expect(source.getByTestId("trace-card-SRC-BUG-1")).toBeVisible();
  await expect(page).toHaveURL(/[?&]element=SRC-BUG-1(&|$)/);
  await shot(page, "atlas-traces-selection-source");

  const modules = await openTraces(page, "modules");
  await expect(modules.locator(".investigation-title")).toContainText("modules");
  await expect(modules.getByTestId("trace-card-MOD-1")).toBeVisible();
  await expect(modules.getByTestId("trace-card-TC-2")).toHaveCount(0);
  await expect(page).toHaveURL(/[?&]element=modules(&|$)/);
  await shot(page, "atlas-traces-selection-modules");
  expect(consoleErrors).toEqual([]);
});

test("traces columns draw readable labelled cards @atlas-traces-readable", async ({ page }) => {
  test.setTimeout(120_000);
  const consoleErrors = collectConsoleErrors(page);
  const workspace = await openTraces(page, "MOD-1");

  const nodes = workspace.locator('[data-testid^="trace-card-"]');
  await expect(nodes.first()).toBeVisible({ timeout: 15_000 });
  const flow = await workspace.getByTestId("trace-columns").boundingBox();
  expect(flow).not.toBeNull();
  const boxes = await nodes.evaluateAll((els) => els.map((e) => {
    const r = e.getBoundingClientRect();
    const id = (e.getAttribute("data-testid") ?? "").replace("trace-card-", "");
    return { id, top: r.top, left: r.left, right: r.right, bottom: r.bottom, width: r.width, text: (e.textContent ?? "").trim() };
  }));
  expect(boxes.length).toBeGreaterThan(2);
  for (const b of boxes) {
    expect(b.text, `label of ${b.id}`).toContain(b.id);
    expect(b.width, `width of ${b.id}`).toBeGreaterThan(60);
    expect(b.left, `${b.id} clipped left`).toBeGreaterThanOrEqual(flow!.x - 1);
    expect(b.right, `${b.id} clipped right`).toBeLessThanOrEqual(flow!.x + flow!.width + 1);
    expect(b.top, `${b.id} clipped top`).toBeGreaterThanOrEqual(flow!.y - 1);
    expect(b.bottom, `${b.id} clipped bottom`).toBeLessThanOrEqual(flow!.y + flow!.height + 1);
  }
  expect(new Set(boxes.map((b) => Math.round(b.left))).size, "cards laid out in level columns").toBeGreaterThan(2);
  await shot(page, "atlas-traces-readable");
  expect(consoleErrors).toEqual([]);
});

test("traces view with its own inspector gets no extra shell column @atlas-no-extra-column", async ({ page }) => {
  test.setTimeout(120_000);
  const consoleErrors = collectConsoleErrors(page);
  await openTraces(page, "MOD-1");

  await expect(page.getByRole("complementary", { name: "Selection inspector" })).toBeVisible();
  await expect(page.locator(".view-card-slot")).toHaveCount(0);
  await expect(page.getByTestId("element-view-quiet-line")).toHaveCount(0);
  await expect(page.getByText("No image view for this element")).toHaveCount(0);
  await expect(page.getByText("Element Detail", { exact: true })).toHaveCount(0);
  await shot(page, "atlas-no-extra-column");
  expect(consoleErrors).toEqual([]);
});
