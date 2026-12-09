import { expect, type Locator, type Page, type TestInfo } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/** Checks the native control's computed colours against theme tokens and WCAG AA. @implements REQ-186 */
async function checkSelectColours(select: Locator, theme: "dark" | "light") {
  const colours = await select.evaluate((el) => {
    const probe = document.createElement("span");
    probe.style.backgroundColor = "var(--bg-input)";
    probe.style.color = "var(--text-secondary)";
    el.parentElement!.appendChild(probe);
    const tokens = getComputedStyle(probe);
    const actual = getComputedStyle(el);
    const result = {
      background: actual.backgroundColor, text: actual.color, colorScheme: actual.colorScheme,
      tokenBackground: tokens.backgroundColor, tokenText: tokens.color,
    };
    probe.remove();
    return result;
  });
  expect(colours.background).toBe(colours.tokenBackground);
  expect(colours.text).toBe(colours.tokenText);
  expect(colours.colorScheme).toBe(theme);
  const rgb = (colour: string) => {
    const match = /^rgb\((\d+), (\d+), (\d+)\)$/.exec(colour);
    expect(match, `expected an opaque computed RGB colour: ${colour}`).not.toBeNull();
    return match!.slice(1).map(Number);
  };
  const background = rgb(colours.background);
  const text = rgb(colours.text);
  const brightness = (channels: number[]) => channels.reduce((sum, c) => sum + c, 0) / 3;
  if (theme === "dark") {
    expect(brightness(background), "Dark select background").toBeLessThan(128);
    expect(brightness(text), "Dark select text").toBeGreaterThan(128);
  } else {
    expect(brightness(background), "Light select background").toBeGreaterThan(128);
    expect(brightness(text), "Light select text").toBeLessThan(128);
  }
  const luminance = (channels: number[]) => {
    const linear = channels.map((channel) => {
      const s = channel / 255;
      return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2];
  };
  const [hi, lo] = [luminance(text), luminance(background)].sort((a, b) => b - a);
  const contrast = (hi + 0.05) / (lo + 0.05);
  expect(contrast, `${theme} report select text contrast`).toBeGreaterThanOrEqual(4.5);
  return { ...colours, contrast };
}

/**
 * The report's native select follows live theme changes, with readable text
 * in both palettes, with and without an active filter. Screenshots and
 * computed colours are attached as evidence.
 * @implements REQ-186
 */
async function checkReportSelectTheme(page: Page, testInfo: TestInfo, filtered: boolean): Promise<void> {
  await page.addInitScript(() => localStorage.setItem("theme", "light"));
  await openElementViewByUrl(page, {
    time: "design", media: "text", view: "report", viewTestId: "view-text-report",
  });
  const report = page.getByTestId("trace-report");
  const select = report.getByRole("combobox", { name: "Status", exact: true });
  await expect(select).toBeVisible();
  await expect(select).toHaveJSProperty("tagName", "SELECT");
  await expect(report.getByTestId("trace-report-row").first()).toBeVisible();
  if (filtered) await select.selectOption({ index: 1 });
  const selectedStatus = await select.inputValue();
  if (filtered) expect(selectedStatus, "a real report filter is selected").not.toBe("");
  await expect(report.getByTestId("trace-report-row").first()).toBeVisible();
  const themeSwitch = page.getByTestId("theme-switch");
  await expect(themeSwitch).toHaveAttribute("data-theme-choice", "light");

  for (const theme of ["dark", "light"] as const) {
    // Exercise the actual theme switch without reloading the report.
    for (let i = 0; i < 3; i++) {
      if (await themeSwitch.getAttribute("data-theme-choice") === theme) break;
      await themeSwitch.click();
    }
    await expect(themeSwitch).toHaveAttribute("data-theme-choice", theme);
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    await expect(select).toBeVisible();
    await expect(select).toHaveValue(selectedStatus);

    const colours = await checkSelectColours(select, theme);
    await testInfo.attach(`report-select-${theme}-colours`, {
      body: JSON.stringify({ theme, selectedStatus, ...colours }, null, 2), contentType: "application/json",
    });
    const path = testInfo.outputPath(`report-select-${theme}.png`);
    await page.screenshot({ path, fullPage: true });
    await testInfo.attach(`report-select-${theme}`, { path, contentType: "image/png" });
  }
}

/** @implements REQ-186 */
test("report select switches between Dark and Light with 4.5:1 contrast @theme-switch select-theme", async ({ page }, testInfo) => {
  await checkReportSelectTheme(page, testInfo, false);
});

/** @implements REQ-186 */
test("selected report filter keeps its value and 4.5:1 contrast through Dark and Light @theme-switch select-theme", async ({ page }, testInfo) => {
  await checkReportSelectTheme(page, testInfo, true);
});

/** Keyboard-focused native report controls retain the active palette. @implements REQ-186 */
test("keyboard-focused report select has Dark and Light colours with 4.5:1 contrast @theme-switch select-theme", async ({ page }, testInfo) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.addInitScript(() => localStorage.setItem("theme", "light"));
  await openElementViewByUrl(page, {
    time: "design", media: "text", view: "report", viewTestId: "view-text-report",
  });
  const report = page.getByTestId("trace-report");
  const select = report.getByRole("combobox", { name: "Status", exact: true });
  await expect(report.getByTestId("trace-report-row").first()).toBeVisible();
  await expect(select).toBeVisible();
  await expect(select).toHaveJSProperty("tagName", "SELECT");
  const themeSwitch = page.getByTestId("theme-switch");
  await expect(themeSwitch).toHaveAttribute("data-theme-choice", "light");

  for (const theme of ["dark", "light"] as const) {
    await test.step(`Check the keyboard-focused report select in ${theme}`, async () => {
      for (let click = 0; click < 3; click++) {
        if (await themeSwitch.getAttribute("data-theme-choice") === theme) break;
        await themeSwitch.click();
      }
      await expect(themeSwitch).toHaveAttribute("data-theme-choice", theme);
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);

      // Enter through Tab so the browser also applies its keyboard focus style.
      await select.focus();
      await page.keyboard.press("Shift+Tab");
      await page.keyboard.press("Tab");
      await expect(select).toBeFocused();
      await expect(select).toHaveJSProperty("selectedIndex", 0);
      expect(await select.evaluate((el) => el.matches(":focus-visible"))).toBe(true);

      const colours = await checkSelectColours(select, theme);
      const name = `report-select-keyboard-focused-${theme}`;
      await testInfo.attach(`${name}-colours`, {
        body: JSON.stringify({ theme, focused: true, ...colours }, null, 2),
        contentType: "application/json",
      });
      const path = testInfo.outputPath(`${name}.png`);
      await page.screenshot({ path, fullPage: true });
      await testInfo.attach(name, { path, contentType: "image/png" });
    });
  }
});

/** All report filters follow a full live theme round trip. @implements REQ-186 */
test("all native report selects keep themed colours and 4.5:1 contrast on Dark-Light-Dark switches @theme-switch select-theme", async ({ page }, testInfo) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.addInitScript(() => localStorage.setItem("theme", "light"));
  await openElementViewByUrl(page, {
    time: "design", media: "text", view: "report", viewTestId: "view-text-report",
  });
  const report = page.getByTestId("trace-report");
  await expect(report.getByTestId("trace-report-row").first()).toBeVisible();
  const selects = report.getByRole("combobox");
  await expect(selects).toHaveCount(3);
  const themeSwitch = page.getByTestId("theme-switch");
  await expect(themeSwitch).toHaveAttribute("data-theme-choice", "light");

  for (const [index, theme] of (["dark", "light", "dark"] as const).entries()) {
    await test.step(`Switch to ${theme} and check every native report select`, async () => {
      for (let click = 0; click < 3; click++) {
        if (await themeSwitch.getAttribute("data-theme-choice") === theme) break;
        await themeSwitch.click();
      }
      await expect(themeSwitch).toHaveAttribute("data-theme-choice", theme);
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      const measurements = [];
      for (const select of await selects.all()) {
        await expect(select).toBeVisible();
        await expect(select).toHaveJSProperty("tagName", "SELECT");
        const label = await select.getAttribute("aria-label");
        measurements.push({ label, ...await checkSelectColours(select, theme) });
      }
      const name = `report-selects-${index + 1}-${theme}`;
      await testInfo.attach(`${name}-colours`, {
        body: JSON.stringify({ theme, measurements }, null, 2), contentType: "application/json",
      });
      const path = testInfo.outputPath(`${name}.png`);
      await page.screenshot({ path, fullPage: true });
      await testInfo.attach(name, { path, contentType: "image/png" });
    });
  }
});

/** Persisted theme colours override the system preference after reload. @implements REQ-186 */
test("native report selects retain Dark and Light colours after reload against the system theme @theme-switch select-theme", async ({ page }, testInfo) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.addInitScript(() => {
    // Seed once so reloading exercises the theme saved by the real switch.
    if (localStorage.getItem("theme") === null) localStorage.setItem("theme", "dark");
  });
  await openElementViewByUrl(page, {
    time: "design", media: "text", view: "report", viewTestId: "view-text-report",
  });
  const report = page.getByTestId("trace-report");
  const themeSwitch = page.getByTestId("theme-switch");
  await expect(themeSwitch).toHaveAttribute("data-theme-choice", "dark");

  for (const theme of ["dark", "light"] as const) {
    await test.step(`${theme} report selects after reload with the opposite system preference`, async () => {
      for (let click = 0; click < 3; click++) {
        if (await themeSwitch.getAttribute("data-theme-choice") === theme) break;
        await themeSwitch.click();
      }
      await expect(themeSwitch).toHaveAttribute("data-theme-choice", theme);
      const systemTheme = theme === "dark" ? "light" : "dark";
      await page.emulateMedia({ colorScheme: systemTheme });
      await page.reload();
      await expect(themeSwitch).toHaveAttribute("data-theme-choice", theme);
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      await expect(report.getByTestId("trace-report-row").first()).toBeVisible();

      const measurements = [];
      for (const label of ["Status", "Delivery", "Relation"]) {
        const select = report.getByRole("combobox", { name: label, exact: true });
        await expect(select).toBeVisible();
        await expect(select).toHaveJSProperty("tagName", "SELECT");
        measurements.push({ label, ...await checkSelectColours(select, theme) });
      }
      const name = `report-selects-reloaded-${theme}`;
      await testInfo.attach(`${name}-colours`, {
        body: JSON.stringify({ theme, systemTheme, measurements }, null, 2),
        contentType: "application/json",
      });
      const path = testInfo.outputPath(`${name}.png`);
      await page.screenshot({ path, fullPage: true });
      await testInfo.attach(name, { path, contentType: "image/png" });
    });
  }
});

/** Default follows live system theme changes for native report controls. @implements REQ-186 */
test("native report selects follow Dark and Light system themes in Default with 4.5:1 contrast @theme-switch select-theme", async ({ page }, testInfo) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await page.addInitScript(() => localStorage.removeItem("theme"));
  await openElementViewByUrl(page, {
    time: "design", media: "text", view: "report", viewTestId: "view-text-report",
  });
  const report = page.getByTestId("trace-report");
  await expect(report.getByTestId("trace-report-row").first()).toBeVisible();
  const selects = report.getByRole("combobox");
  await expect(selects).toHaveCount(3);

  for (const theme of ["dark", "light"] as const) {
    await test.step(`Default report selects follow the ${theme} system theme`, async () => {
      await page.emulateMedia({ colorScheme: theme });
      await expect(page.getByTestId("theme-switch")).toHaveAttribute("data-theme-choice", "default");
      await expect(page.locator("html")).not.toHaveAttribute("data-theme");

      const measurements = [];
      for (const select of await selects.all()) {
        await expect(select).toBeVisible();
        await expect(select).toHaveJSProperty("tagName", "SELECT");
        await expect(select).toHaveCSS("color-scheme", theme);
        measurements.push({ label: await select.getAttribute("aria-label"), ...await checkSelectColours(select, theme) });
      }
      const name = `report-selects-default-${theme}`;
      await testInfo.attach(`${name}-colours`, {
        body: JSON.stringify({ theme, measurements }, null, 2), contentType: "application/json",
      });
      const path = testInfo.outputPath(`${name}.png`);
      await page.screenshot({ path, fullPage: true });
      await testInfo.attach(name, { path, contentType: "image/png" });
    });
  }
});
