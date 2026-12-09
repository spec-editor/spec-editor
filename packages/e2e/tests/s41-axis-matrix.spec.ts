import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * S41 — the axis matrix (WID-012): click, catalog slots without a network
 * request, keyboard, URL path, connector segments at 1440x900 and a
 * screenshot of the Run → Graph path. Run with `--grep @axis-matrix`.
 *
 * @implements WID-012
 */
const open = { elementId: "MOD-1", time: "design", media: "text", window: "7d" };
const matrix = (page: import("@playwright/test").Page) => page.locator('[data-spec-id="WID-012"]');
const param = (page: import("@playwright/test").Page, key: string) => new URL(page.url()).searchParams.get(key);

test.use({ viewport: { width: 1440, height: 900 } });

test("axis-matrix click changes one axis @axis-matrix", async ({ page }) => {
  await openElementViewByUrl(page, open);
  await page.locator('[data-testid="axis-time-run"]').click();
  await expect.poll(() => param(page, "time")).toBe("run");
  await expect(page.locator('[data-testid="axis-media-text"]')).toHaveAttribute("aria-selected", "true");
  await page.locator('[data-testid="axis-media-image"]').click();
  await expect.poll(() => param(page, "media")).toBe("image");
  await expect(page.locator('[data-testid="axis-time-run"]')).toHaveAttribute("aria-selected", "true");
  await expect(matrix(page).locator('[role="tab"][aria-selected="true"]')).toHaveCount(3);
});

test("axis-matrix catalog slots make no fetch @axis-matrix", async ({ page }) => {
  await openElementViewByUrl(page, open);
  await page.waitForLoadState("networkidle");
  // Slots come from the in-memory view catalog: they render with every MCP call held back.
  await page.route("**/mcp", () => new Promise(() => {}));
  await page.locator('[data-testid="axis-media-dynamic"]').click();
  const slots = matrix(page).locator('[data-testid="axis-switcher-view"] [role="tab"]');
  await expect(slots).toHaveCount(3);
  await expect(slots.first()).toBeEnabled();
  await expect(slots.first()).not.toHaveText("");
});

test("axis-matrix keyboard selects cells @axis-matrix", async ({ page }) => {
  await openElementViewByUrl(page, open);
  await page.locator('[data-testid="axis-time-design"]').focus();
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await expect.poll(() => param(page, "time")).toBe("run");
  await page.keyboard.press("Tab");
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await expect.poll(() => param(page, "media")).toBe("image");
});

test("axis-matrix url path round-trips @axis-matrix", async ({ page }) => {
  await openElementViewByUrl(page, { ...open, time: "run", media: "image" });
  await expect(page.locator('[data-testid="axis-time-run"]')).toHaveAttribute("aria-selected", "true");
  await expect(page.locator('[data-testid="axis-media-image"]')).toHaveAttribute("aria-selected", "true");
  await expect(page.locator('[data-testid="axis-time-design"]')).toHaveAttribute("aria-selected", "false");
  expect(param(page, "time")).toBe("run");
  expect(param(page, "media")).toBe("image");
});

test("axis-matrix connector segments at 1440x900 @axis-matrix", async ({ page }) => {
  await openElementViewByUrl(page, open);
  const connector = matrix(page).locator('[data-testid="axis-connector"]');
  await expect(connector).toHaveCount(1);
  const d = (await connector.locator("path").first().getAttribute("d")) ?? "";
  expect(d.match(/M/g) ?? []).toHaveLength(2);
});

test("axis-matrix run graph screenshot @axis-matrix", async ({ page }) => {
  // Other specs add questions to the worker's shared project. This geometry
  // reference needs a fixed badge; S72 checks the server's changing counts.
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON() as { id: unknown; params?: { name?: string } };
    if (body?.params?.name !== "inbox") return route.fallback();
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0", id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify({
          open_count: 1, open_count_owner: 1, open_count_team: 0, questions: [],
        }) }] },
      }),
    });
  });
  await openElementViewByUrl(page, { ...open, time: "run", media: "image" });
  await expect(matrix(page).getByTestId("axis-inbox-count")).toHaveText("1");
  await expect(matrix(page)).toHaveScreenshot("axis-matrix-run-graph.png");
});
