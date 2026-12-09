import fs from "node:fs";
import path from "node:path";
import { expect } from "@playwright/test";
import { test } from "../tests/console-guard.js";
import { OSS_ELEMENT_VIEW_AXES, openElementViewByUrl } from "../tests/helpers.js";
import { runDir } from "./demo-helpers.js";
import { writeGalleryPage } from "./gallery-page.js";

/**
 * Release gallery: one screenshot per menu section (each time x media screen
 * of the shell) in the light and the dark theme at 1440x900, all in one folder
 * `<run>/gallery/` as `<time>-<media>-<theme>.png` (stable names for the site
 * and README). Runs on the stand from the clean seeded project.
 *
 * @implements REQ-201
 */
const THEMES = ["light", "dark"] as const;
const SCREENS = {
  "design-text": { view: "diagram", root: "model-dashboard" },
  "design-image": { view: "atlas", root: "canvas" },
  "design-dynamic": { view: "interaction", root: "interaction-view" },
  "run-text": { view: "run-log", root: "run-text-log" },
  "run-image": { view: "lifecycle", root: "view-run-image" },
  "run-dynamic": { view: "run-events", root: "view-event-graph" },
} as const;

test.use({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 });

for (const theme of THEMES) {
  test.describe(`gallery: ${theme}`, () => {
    test.use({ colorScheme: theme });
    for (const { time, media } of OSS_ELEMENT_VIEW_AXES) {
      test(`${time}-${media} @release-gallery`, async ({ page }, testInfo) => {
        // Each image starts in a fresh context; a previously selected tab,
        // element, or filter cannot change the next screen's composition.
        await page.addInitScript((t) => localStorage.setItem("theme", t), theme);
        const screen = SCREENS[`${time}-${media}`];
        await openElementViewByUrl(page, { time, media, view: screen.view, viewTestId: screen.root });
        await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
        await expect(page.getByTestId(`axis-time-${time}`)).toHaveAttribute("aria-selected", "true");
        await expect(page.getByTestId(`axis-media-${media}`)).toHaveAttribute("aria-selected", "true");
        await expect(page.locator('[data-spec-id="WID-014"] .aspect-header').first()).toBeVisible();
        await expect(page.locator(
          '.loading-state:visible, [data-testid="event-graph-loading"], .se-atlas[role="status"]',
        )).toHaveCount(0);
        await expect(page.locator(
          '[data-testid="plugin-load-error"], [data-testid="event-graph-error"], [data-testid="run-text-log-error"], .error-state:visible, .se-atlas[role="alert"]',
        )).toHaveCount(0);
        if (screen.view === "atlas") {
          await expect(page.getByTestId("canvas")).toHaveAttribute("data-layout-state", "ready");
          await expect(page.getByTestId("canvas")).toHaveAttribute("data-camera-state", "ready");
        } else if (screen.view === "diagram") {
          await expect(page.getByTestId("aspect-dashboard-row").first()).toBeVisible();
        } else if (screen.view === "interaction") {
          await expect(page.getByTestId("interaction-diagram").locator("svg")).toBeVisible();
        } else if (screen.view === "run-log") {
          await expect(page.getByTestId("run-text-log-line").first()).toBeVisible();
        } else if (screen.view === "lifecycle") {
          // The view root mounts before its graph and coverage data arrive.
          await expect(page.getByTestId("aspect-overview-node").first()).toBeVisible();
          // The clean seed holds no top-level requirement, so the matrix body may be empty.
          await expect(page.getByTestId("coverage-matrix").locator("thead")).toBeVisible();
          await expect(page.locator('[data-testid="coverage-matrix-cell"][data-state]')).toHaveCount(0);
        } else if (screen.view === "run-events") {
          await expect(page.getByTestId("event-graph-bin").first()).toBeVisible();
        }
        await page.evaluate(() => document.fonts.ready.then(() => undefined));
        await page.mouse.move(1439, 899);

        const dir = path.join(runDir(), "gallery");
        fs.mkdirSync(dir, { recursive: true });
        const name = `${time}-${media}-${theme}.png`;
        const output = path.join(dir, name);
        const png = await page.screenshot({ path: output, fullPage: false, animations: "disabled", caret: "hide", scale: "css" });
        expect([png.readUInt32BE(16), png.readUInt32BE(20)], "PNG dimensions").toEqual([1440, 900]);
        writeGalleryPage(runDir());
        await testInfo.attach(name, { path: output, contentType: "image/png" });
      });
    }
  });
}
