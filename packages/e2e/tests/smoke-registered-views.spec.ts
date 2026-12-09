import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { OSS_ELEMENT_VIEW_AXES, openElementViewByUrl } from "./helpers.js";

/**
 * COM-1491 -- one deterministic smoke test: every registered view, opened by
 * address for Design and Run × Text, Graph and Dynamic at 1440×900, mounts its
 * root marker with no console error. The failure message names every view
 * that failed, not just the first.
 *
 * @implements COM-1491
 */
test("smoke: every registered view mounts without a console error @smoke-registered-views", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const errors: string[] = [];
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));

  const failures: string[] = [];
  for (const axes of OSS_ELEMENT_VIEW_AXES) {
    const name = `${axes.time}×${axes.media}`;
    errors.length = 0;
    try {
      await openElementViewByUrl(page, { elementId: "MOD-1", time: axes.time, media: axes.media, viewTestId: axes.viewTestId });
      if (!axes.viewTestId) {
        // Plugin-provided cell: some view root must be mounted.
        await page
          .locator('[data-testid^="view-"], [data-spec-id]')
          .first()
          .waitFor({ state: "visible", timeout: 15_000 });
      }
    } catch (e) {
      failures.push(`${name}: root marker ${axes.viewTestId ?? "view-*"} did not mount (${(e as Error).message.split("\n")[0]})`);
      continue;
    }
    if (errors.length) failures.push(`${name}: console error: ${errors[0]}`);
  }
  expect(failures, `views that failed to mount:\n${failures.join("\n")}`).toEqual([]);
});

/**
 * COM-1491 -- the agents timeline run-details tooltip scenario.
 *
 * @implements COM-1491
 */
test("smoke: agents timeline run-details tooltip shows @smoke-registered-views", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "dynamic", window: "24h" });
  await page.getByRole("tab", { name: "Agents" }).or(page.getByRole("button", { name: "Agents" })).first().click();
  const capsule = page.locator('.timeline-capsule[aria-label="Triage checkout timeout"]').first();
  await expect(capsule).toBeVisible({ timeout: 15_000 });
  await capsule.hover();
  await expect(page.locator(".timeline-details-card[role=tooltip]")).toBeVisible();
});
