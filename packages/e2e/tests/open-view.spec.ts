import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { OPEN_VIEW_TIMEOUT_MS, openView } from "./helpers.js";

/**
 * openView opens a view through the page address and, when the awaited root
 * never appears, rejects within 20 s naming the address and the element.
 *
 * @implements REQ-081
 */
test("openView opens a view through the page address axes", async ({ page }) => {
  await openView(page, "diagram");
  expect(page.url()).toContain("time=design");
  expect(page.url()).toContain("media=text");
});

test("openView failure names the address and the awaited element within 20 seconds", async ({ page }) => {
  const started = Date.now();
  const err = await openView(page, "diagram", { baseUrl: "http://127.0.0.1:1/" }).then(
    () => null,
    (e: Error) => e,
  );
  expect(err).not.toBeNull();
  expect(Date.now() - started).toBeLessThan(OPEN_VIEW_TIMEOUT_MS + 2_000);
  expect(err!.message).toContain("?time=design&media=text");
  expect(err!.message).toContain('[data-testid="view-diagram"]');
});
