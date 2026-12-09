import { expect, type Locator, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";
import { atlasFixture } from "./atlas-fixture.js";

/** @implements COM-1918 @implements COM-1532 */
async function themeColor(page: Page, token: string): Promise<string> {
  return page.evaluate((name) => {
    const probe = document.createElement("span");
    probe.style.color = `var(${name})`;
    document.body.append(probe);
    const color = getComputedStyle(probe).color;
    probe.remove();
    return color;
  }, token);
}

async function capture(page: Page, theme: string, state: string) {
  const name = `atlas-edit-${theme}-${state}`;
  const path = test.info().outputPath(`${name}.png`);
  await page.screenshot({ path });
  await test.info().attach(name, { path, contentType: "image/png" });
}

const knobX = (knob: Locator) => knob.evaluate((element) => element.getBoundingClientRect().x);

for (const theme of ["light", "dark"]) {
  test(`Edit has a themed track and knob, keyboard focus and session persistence in ${theme} @atlas-edit-switch`, async ({ page }) => {
    await page.addInitScript((value) => localStorage.setItem("theme", value), theme);
    await atlasFixture(page);
    await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
    await expect(page.getByTestId("canvas")).toHaveAttribute("data-layout-state", "ready");
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);

    const control = page.getByTestId("atlas-edit-toggle");
    const toggle = control.getByRole("switch", { name: "Edit", exact: true });
    const track = control.locator('span[aria-hidden="true"]');
    const knob = track.locator("span");
    // CON-190 is the control element the switch root carries; COM-1918 is the component it implements.
    await expect(control).toHaveAttribute("data-spec-id", "CON-190");
    await expect(control).toHaveCSS("border-top-width", "0px");
    await expect(toggle).toHaveAttribute("type", "checkbox");
    await expect(toggle).not.toBeChecked();
    await expect(track).toBeVisible();
    await expect(knob).toBeVisible();
    await expect(track).toHaveCSS("background-color", await themeColor(page, "--bg-input"));
    await expect(knob).toHaveCSS("background-color", await themeColor(page, "--text-muted"));
    const offX = await knobX(knob);
    await capture(page, theme, "off");

    // Tab back onto the native checkbox to exercise a real keyboard focus ring.
    await toggle.focus();
    await page.keyboard.press("Tab");
    await page.keyboard.press("Shift+Tab");
    await expect(toggle).toBeFocused();
    await expect(track).toHaveCSS("outline-style", "solid");
    await expect(track).toHaveCSS("outline-color", await themeColor(page, "--accent"));
    await page.keyboard.press("Space");
    await expect(toggle).toBeChecked();
    await expect(track).toHaveCSS("background-color", await themeColor(page, "--accent"));
    await expect(knob).toHaveCSS("background-color", await themeColor(page, "--on-accent"));
    await expect.poll(() => knobX(knob)).toBeCloseTo(offX + 12, 0);
    expect(await page.evaluate(() => (window as any).__atlasEmbeddingTest.mounts)).toBe(1);
    await capture(page, theme, "on");

    await page.reload();
    await expect(toggle).toBeChecked();
    await toggle.press("Space");
    await expect(toggle).not.toBeChecked();
    await toggle.check();
    await expect(toggle).toBeChecked();
    await toggle.uncheck();
    await expect(toggle).not.toBeChecked();
    await control.click();
    await expect(toggle).toBeChecked();
    await control.click();
    await expect(toggle).not.toBeChecked();
    await page.reload();
    await expect(toggle).not.toBeChecked();
  });
}
