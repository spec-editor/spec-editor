import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/**
 * SRC-BUG-1050: a Code location opens the file view, a trace continues to code
 * and tests, and a direct trace address keeps the Traces view. Each test takes a
 * screenshot and fails on any console error.
 *
 * @implements CON-143
 * @implements WID-127
 * @implements REQ-255
 */
const FILE = "src/orders/service.py";
const LINE = 42;

function watchConsole(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (msg) => { if (msg.type() === "error") errors.push(msg.text()); });
  page.on("pageerror", (err) => errors.push(String(err)));
  return errors;
}

test("a Code location in the model Content tab opens the file view at the line @code-location-opens-file-regression", async ({ page }) => {
  test.setTimeout(180_000);
  const errors = watchConsole(page);
  const reads: Array<Record<string, unknown>> = [];
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string; arguments?: Record<string, unknown> } } | undefined;
    try { body = route.request().postDataJSON(); } catch { body = undefined; }
    if (body?.params?.name !== "read_file") return route.continue();
    const args = body.params.arguments ?? {};
    reads.push(args);
    const start = Number(args.start_line ?? 1), end = Number(args.end_line ?? 80);
    const lines = Array.from({ length: 80 }, (_, i) => (i + 1 === LINE ? "def place_order(order):" : `# line ${i + 1}`));
    await route.fulfill({
      status: 200, contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify({ file: args.file_path, start_line: start, end_line: end, content: lines.slice(start - 1, end).join("\n") }) }] } }),
    });
  });

  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
  const input = page.locator("input[data-atlas-omnibox]");
  await input.pressSequentially("SRC-BP-001");
  await page.locator(".search-results button").filter({ hasText: "customer discount" }).click();
  const inspector = page.getByRole("complementary", { name: "Selection inspector" });
  await inspector.getByRole("tab", { name: "Content" }).click();
  await expect(inspector.locator("pre.markdown-content")).toBeVisible({ timeout: 15_000 });

  // The fixture element has no Code location of its own: add the control Atlas renders for one.
  await inspector.locator("pre.markdown-content").evaluate((pre, { file, line }) => {
    const button = document.createElement("button");
    button.className = "code-location";
    button.setAttribute("aria-label", `Show file ${file}`);
    const code = document.createElement("code");
    code.textContent = `${file}:${line}`;
    button.appendChild(code);
    pre.parentElement!.appendChild(button);
  }, { file: FILE, line: LINE });
  await inspector.locator("button.code-location").click();

  const viewer = page.getByTestId("code-viewer");
  await expect(viewer).toBeVisible({ timeout: 15_000 });
  await expect(viewer).toContainText(`${FILE}:${LINE}`);
  const active = viewer.getByTestId("code-viewer-line-active");
  await expect(active).toHaveAttribute("data-line", String(LINE));
  await expect(active).toContainText("def place_order");
  expect(reads.some((r) => r.file_path === FILE)).toBe(true);
  await step(page, null, "code location opens file view");
  expect(errors).toEqual([]);
});

test("a trace continues from the component to its code and tests @traces-continue-to-code-regression", async ({ page }) => {
  test.setTimeout(120_000);
  const errors = watchConsole(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "image", view: "trace" });
  const workspace = page.getByTestId("trace-workspace");
  await expect(workspace).toBeVisible({ timeout: 30_000 });
  for (const id of ["MOD-1", "IMP-1", "TC-1"]) {
    await expect(workspace.getByTestId(`trace-card-${id}`)).toBeVisible({ timeout: 15_000 });
  }
  await step(page, null, "trace reaches code and tests");
  expect(errors).toEqual([]);
});

test("a direct address with view=trace and element opens that element's trace @traces-direct-address-regression", async ({ page }) => {
  test.setTimeout(120_000);
  const errors = watchConsole(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "image", view: "trace" });
  await expect(page.getByTestId("view-trace")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("trace-workspace").getByTestId("trace-card-MOD-1")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText(/unavailable for the project overview|Using map/i)).toHaveCount(0);
  await expect(page).toHaveURL(/view=trace/);
  await expect(page).toHaveURL(/element=MOD-1/);
  await expect(page.getByTestId("view-atlas")).toHaveCount(0);
  await step(page, null, "direct trace address keeps traces");
  expect(errors).toEqual([]);
});
