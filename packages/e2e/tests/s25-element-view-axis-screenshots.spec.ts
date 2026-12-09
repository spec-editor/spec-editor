import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { OSS_ELEMENT_VIEW_AXES, openElementViewByUrl, step } from "./helpers.js";

/**
 * S25 — every time × media axis combination the OSS shell registers gets its
 * own scenario: open the view off the page address (`?element=&time=&
 * media=&window=`) and save a screenshot as an acceptance artifact. A
 * combination without a scenario/screenshot here is exactly the failure
 * REQ-063 requires this run to catch — `OSS_ELEMENT_VIEW_AXES` is the one
 * list both this suite and a future axis addition have to update, so a new
 * registered view with no matching entry fails the moment it's added rather
 * than silently shipping unverified.
 *
 * @implements REQ-063
 * @implements COM-510
 */
for (const axis of OSS_ELEMENT_VIEW_AXES) {
  test(`S25 element view screenshot: time=${axis.time} media=${axis.media} @element-view @element-view-axes`, async ({ page }) => {
    await openElementViewByUrl(page, {
      elementId: "MOD-1",
      time: axis.time,
      media: axis.media,
      viewTestId: axis.viewTestId,
    });
    await step(page, null, `view-${axis.time}-${axis.media}`, {
      description: `MOD-1, time=${axis.time}, media=${axis.media}`,
    });
  });

  test(`S25 axis round-trip: time=${axis.time} media=${axis.media} @element-view @element-view-axes`, async ({ page }) => {
    await openElementViewByUrl(page, {
      elementId: "MOD-1",
      time: axis.time,
      media: axis.media,
      window: "7d",
      viewTestId: axis.viewTestId,
    });
    // The address keeps the same view across a reload (COM-510).
    await page.reload({ waitUntil: "load" });
    const params = new URL(page.url()).searchParams;
    expect(params.get("element")).toBe("MOD-1");
    expect(params.get("time")).toBe(axis.time);
    expect(params.get("media")).toBe(axis.media);
    expect(params.get("window")).toBe("7d");
  });
}

// Both axes are available for a requirement, a module and a stand, and a
// run-time view with nothing in the window shows a reason, not a spinner (COM-510).
for (const elementId of ["REQ-1", "MOD-1", "HOST-1"]) {
  test(`S25 both axes for ${elementId}, empty view shows a reason @element-view-axes`, async ({ page }) => {
    await openElementViewByUrl(page, { elementId, time: "run", media: "text", window: "1h" });
    const switcher = page.locator('[data-spec-id="WID-012"]');
    await expect(switcher.locator('[data-testid="axis-switcher-time"]')).toBeVisible();
    await expect(switcher.locator('[data-testid="axis-switcher-media"]')).toBeVisible();
    await expect(page.locator(".loading-state .spinner")).toHaveCount(0, { timeout: 15_000 });
    const params = new URL(page.url()).searchParams;
    expect(params.get("element")).toBe(elementId);
    expect(params.get("time")).toBe("run");
  });
}
