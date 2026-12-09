import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * S43 — the «Reengineer» header button (WID-093) next to the Breakpoint button
 * on the time×media axis cells: it opens the reengineer form with directory,
 * depth and phases, raises no console error or error toast, and the opened form
 * has a reference screenshot. The action comes from the cycle plugin, so the
 * test is skipped on an OSS-only tree.
 *
 * @implements WID-093
 */
const CYCLE_PLUGIN = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..", "plugins", "cycle");
test.skip(!fs.existsSync(CYCLE_PLUGIN), "header actions come from the cycle plugin, absent on an OSS-only tree");

const cells = [
  { time: "design", media: "text" },
  { time: "design", media: "image" },
  { time: "run", media: "text" },
];

for (const cell of cells) {
  test(`S43 Reengineer header button opens the form: ${cell.time} × ${cell.media} @header-reengineer`, async ({ page }) => {
    const errors: string[] = [];
    page.on("console", (msg) => {
      if (msg.type() === "error") errors.push(msg.text());
    });
    await openElementViewByUrl(page, { elementId: "MOD-1", time: cell.time, media: cell.media, window: "7d" });
    const header = page.locator('[data-spec-id="WID-056"]');
    const reengineer = header.locator('[data-testid="reengineer-shortcut"]');
    // REQ-176: a view with its own toolbar keeps the header actions behind "More controls".
    const more = header.getByRole("button", { name: "More controls" });
    if ((await more.count()) > 0 && !(await reengineer.isVisible())) await more.click();
    await expect(page.locator('[data-testid="breakpoint-button"]')).toBeVisible();
    await expect(reengineer).toBeVisible();
    await reengineer.click();

    const form = page.getByRole("dialog", { name: "Reengineer from code" });
    await expect(form).toBeVisible();
    await expect(form.locator('[data-testid="run-agent-code-dir"]')).toBeVisible();
    await expect(form.locator('[data-testid="run-agent-deep"]')).toBeVisible();
    await expect(form.locator('[data-testid="run-agent-phases"]')).toBeVisible();
    await expect(page.locator('.toast-error, [data-testid="error-toast"]')).toHaveCount(0);
    expect(errors).toEqual([]);

    // Rounded dialog corners can differ by two compositing pixels.
    await expect(form).toHaveScreenshot(`header-reengineer-form-${cell.time}-${cell.media}.png`, { maxDiffPixels: 4 });
  });
}
