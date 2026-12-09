import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, openView } from "./helpers.js";

/**
 * CON-149 / CON-150 — one question line in the shell header row; the Run × Image
 * tab is named Trace while its view id stays `lifecycle`.
 */
test("Question line in the shell header row and Trace tab name @view-question-line", async ({ page }) => {
  await openView(page, "diagram");
  await expect(page.locator('[data-spec-id="CON-149"]')).toHaveCount(1);
  await expect(page.getByTestId("view-question-line")).not.toBeEmpty();
  await openView(page, "lifecycle");
  await expect(page.getByTestId("view-question-line")).toContainText("confirmed by the running system");
  await expect(page.getByRole("tab", { name: "Trace", exact: true })).toBeVisible();
  await expect(page.getByRole("tab", { name: "Lifecycle", exact: true })).toHaveCount(0);
});

/**
 * Every time × media view at 1440x900: exactly one question line in the shell header row
 * (with its main number where the view has one), no question row under the tabs,
 * no screen name, content starting directly under the header row (one row higher,
 * no question row in the gap), no console error and no error toast; one screenshot
 * per view.
 *
 * @implements CON-149
 */
const SCREEN_NAMES = ["Inbox", "Report", "Agents", "Delivery", "Events", "Interaction", "Spec", "Overview", "Trace", "Editor", "Diagram"];
const TIMES = ["design", "run"] as const;
const MEDIA = ["text", "image", "dynamic"] as const;

for (const time of TIMES) {
  for (const media of MEDIA) {
    test(`Every ${time} x ${media} view has one question line @view-question-line`, async ({ page }, info) => {
      await page.setViewportSize({ width: 1440, height: 900 });
      const consoleErrors: string[] = [];
      page.on("console", (m) => {
        if (m.type() === "error") consoleErrors.push(m.text());
      });
      await openElementViewByUrl(page, { time, media });
      // Atlas views: the one line sits in the breadcrumb row (CON-149's child control), not the toolbar row.
      const atlasLine = page.locator('.breadcrumbs [data-testid="atlas-view-question"]');
      if (time === "design" && media === "image") {
        await expect(atlasLine).toHaveCount(1);
        await expect(atlasLine).toBeVisible();
        await expect(atlasLine).toContainText("?");
        await expect(page.locator('.slim-toolbar [data-testid="view-question-line"]')).toHaveCount(0);
        await expect(page.getByText("What does this view show?")).toHaveCount(0);
        await page.screenshot({ path: info.outputPath(`view-${time}-${media}.png`) });
        return;
      }
      const line = page.getByTestId("view-question-line");
      await expect(line).toHaveCount(1);
      await expect(line).toBeVisible();
      await expect(line).not.toBeEmpty();
      await expect(page.locator('[data-spec-id="CON-149"]')).toHaveCount(1);
      // One line, inside the shell header row; none under the tabs or in the content.
      await expect(page.locator('.slim-toolbar [data-testid="view-question-line"]')).toHaveCount(1);
      await expect(page.locator('.view-question-host, .main-body [data-testid="view-question-line"]')).toHaveCount(0);
      // The header row carries the question, not a screen name.
      const text = ((await line.textContent()) ?? "").trim();
      expect(text).toContain("?");
      expect(SCREEN_NAMES).not.toContain(text);
      expect(((await page.locator(".slim-toolbar-title").first().textContent()) ?? "").trim()).toBe(text);
      // Content starts right under the header row: no row of its own for the question.
      const geometry = await page.evaluate(() => {
        const bar = document.querySelector(".slim-toolbar")!.getBoundingClientRect();
        const content = document.querySelector(".main-body")!.getBoundingClientRect();
        const lineBox = document.querySelector('[data-testid="view-question-line"]')!.getBoundingClientRect();
        const stray = [...document.querySelectorAll("body *")].filter((el) => {
          const r = el.getBoundingClientRect();
          return r.height > 2 && r.top >= bar.bottom - 1 && r.bottom <= content.top + 1 && /\?/.test(el.textContent ?? "");
        });
        return {
          gap: content.top - bar.bottom,
          lineInBar: lineBox.top >= bar.top - 1 && lineBox.bottom <= bar.bottom + 1,
          stray: stray.length,
        };
      });
      expect(geometry.lineInBar).toBe(true);
      expect(geometry.gap).toBeLessThanOrEqual(2);
      expect(geometry.stray).toBe(0);
      const numbers = line.locator(".view-question-number");
      if ((await numbers.count()) > 0) await expect(numbers).toHaveCount(1);
      await expect(page.locator('.toast-error, [data-testid*="toast-error"]')).toHaveCount(0);
      expect(consoleErrors).toEqual([]);
      await page.screenshot({ path: info.outputPath(`view-${time}-${media}.png`) });
    });
  }
}

/**
 * On each screen the first content row starts one row higher: directly under the
 * shell header row that holds the question line, with no question row in between.
 *
 * @implements CON-149
 */
for (const time of TIMES) {
  for (const media of MEDIA) {
    test(`${time} x ${media} content starts right under the header row @view-question-line-height`, async ({ page }) => {
      await page.setViewportSize({ width: 1440, height: 900 });
      await openElementViewByUrl(page, { time, media });
      const inAtlas = time === "design" && media === "image";
      await expect(page.locator('.slim-toolbar [data-testid="view-question-line"]')).toHaveCount(inAtlas ? 0 : 1);
      if (inAtlas) await expect(page.locator('.breadcrumbs [data-testid="atlas-view-question"]')).toHaveCount(1);
      await expect(page.locator(".view-question-host")).toHaveCount(0);
      const geometry = await page.evaluate((atlas) => {
        const bar = document.querySelector(".slim-toolbar")!.getBoundingClientRect();
        const body = document.querySelector(".main-body")!.getBoundingClientRect();
        const center = document.querySelector(".panel-center")!.getBoundingClientRect();
        // Atlas keeps the line in its breadcrumb row, which sits directly under the header row.
        const line = (atlas ? bar : document.querySelector('[data-testid="view-question-line"]')!.getBoundingClientRect());
        // Anything visible with text that sits between the header row and the content is a stray row.
        const inGap = [...document.querySelectorAll("body *")].filter((el) => {
          const r = el.getBoundingClientRect();
          return r.height > 2 && r.top >= bar.bottom - 1 && r.bottom <= center.top + 1 && (el.textContent ?? "").trim() !== "";
        });
        return {
          bodyGap: body.top - bar.bottom,
          contentGap: center.top - bar.bottom,
          lineInBar: line.top >= bar.top - 1 && line.bottom <= bar.bottom + 1,
          inGap: inGap.map((el) => el.className || el.tagName),
        };
      }, inAtlas);
      expect(geometry.lineInBar).toBe(true);
      expect(geometry.bodyGap).toBeLessThanOrEqual(2);
      expect(geometry.contentGap).toBeLessThanOrEqual(2);
      expect(geometry.inGap).toEqual([]);
    });
  }
}

/** The Inbox has a main number: the count of what waits, shown in the same line. @implements CON-149 */
test("Inbox question line carries its main number @view-question-line", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openView(page, "inbox");
  const line = page.getByTestId("view-question-line");
  await expect(line).toHaveCount(1);
  await expect(line.locator(".view-question-number")).toHaveText(/^\s*Waiting: \d+$/);
});
