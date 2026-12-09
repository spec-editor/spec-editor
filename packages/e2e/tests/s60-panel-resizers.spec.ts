import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { OPEN_VIEW_TIMEOUT_MS, openElementViewByUrl, selectFromElementTree } from "./helpers.js";

/**
 * S60 — side panel resizers at 1440x900: drag and double-click reset
 * (WID-109), always-visible grip / 10 px pointer area / tooltip in light and
 * dark (CON-106), right panel limits and restore after reload (CON-107).
 *
 * @implements WID-109
 * @implements CON-106
 * @implements CON-107
 */
const VIEWPORT = { width: 1440, height: 900 };
const TIP = "Drag to resize · double-click to reset";
const LEFT = { id: "panel-left-resizer", panel: ".panel-left", def: 320 };
const RIGHT = { id: "panel-right-resizer", panel: ".panel-right", def: 320, min: 280, max: Math.round(VIEWPORT.width * 0.6) };
type Side = typeof LEFT | typeof RIGHT;
type Theme = "light" | "dark";

/** Design × Dynamic keeps the shared right panel beside the main view. */
async function open(page: Page): Promise<void> {
  await page.setViewportSize(VIEWPORT);
  await openElementViewByUrl(page, { time: "design", media: "dynamic" });
  await showRightPanel(page);
}

async function showRightPanel(page: Page): Promise<void> {
  await selectFromElementTree(page, "MOD-1");
  for (const s of [LEFT, RIGHT]) await page.getByTestId(s.id).waitFor({ state: "visible", timeout: OPEN_VIEW_TIMEOUT_MS });
}

async function setTheme(page: Page, theme: Theme): Promise<void> {
  await page.evaluate((t) => {
    localStorage.setItem("theme", t);
    document.documentElement.setAttribute("data-theme", t);
  }, theme);
}

const widthOf = async (page: Page, s: Side) => Math.round((await page.locator(s.panel).first().boundingBox())!.width);

/** Pointer-event drag of a resizer by `dx` px, then the pointer leaves it. */
async function dragBy(page: Page, s: Side, dx: number): Promise<void> {
  const box = (await page.getByTestId(s.id).boundingBox())!;
  const x = box.x + box.width / 2;
  const y = box.y + box.height / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + dx / 2, y, { steps: 5 });
  await page.mouse.move(x + dx, y, { steps: 5 });
  await page.mouse.up();
  await parkPointer(page);
}

/** Moves the pointer off both resizers (the slim toolbar's empty centre). */
const parkPointer = (page: Page) => page.mouse.move(640, 4);

test("S60 drag moves the border, double-click resets @panel-resizer-drag", async ({ page }) => {
  await open(page);
  expect(await widthOf(page, RIGHT)).toBe(RIGHT.def);
  // The 320 px hook default is raised by `.panel-left { min-width: min-content }` (axis matrix), so read it.
  const leftDef = await widthOf(page, LEFT);
  expect(leftDef).toBeGreaterThanOrEqual(LEFT.def);

  await dragBy(page, RIGHT, -200);
  expect(Math.abs((await widthOf(page, RIGHT)) - (RIGHT.def + 200))).toBeLessThanOrEqual(1);
  // Start above the matrix's min-content width, where the border can move
  // through the full drag distance without being clamped by the layout.
  await page.getByTestId(LEFT.id).press("End");
  const leftBefore = await widthOf(page, LEFT);
  await dragBy(page, LEFT, -100);
  expect(Math.abs((await widthOf(page, LEFT)) - (leftBefore - 100))).toBeLessThanOrEqual(1);

  await page.getByTestId(RIGHT.id).dblclick();
  expect(await widthOf(page, RIGHT)).toBe(RIGHT.def);
  await page.getByTestId(LEFT.id).dblclick();
  expect(await widthOf(page, LEFT)).toBe(leftDef);
});

test("S60 grip visible without hover in light and dark, 10px area, tooltip @panel-resizer-visible", async ({ page }) => {
  await open(page);
  for (const theme of ["light", "dark"] as const) {
    await setTheme(page, theme);
    await page.getByTestId(RIGHT.id).dblclick();
    await parkPointer(page);
    for (const s of [LEFT, RIGHT]) {
      const el = page.getByTestId(s.id);
      await expect(el).toBeVisible();
      await expect(el).toHaveAttribute("data-tip", TIP);
      await expect(el).toHaveCSS("cursor", "col-resize");
      expect(Math.round((await el.boundingBox())!.width)).toBe(10);
      const drawn = await el.evaluate((n) => {
        const grip = getComputedStyle(n, "::after");
        const strip = getComputedStyle(n, "::before");
        return {
          content: grip.content,
          gripHeight: parseFloat(grip.height),
          gripOpacity: Number(grip.opacity),
          gripColour: grip.backgroundColor,
          stripWidth: strip.width,
          stripColour: strip.backgroundColor,
          hovered: n.matches(":hover"),
        };
      });
      expect(drawn.hovered).toBe(false);
      expect(drawn.content).not.toBe("none");
      expect(drawn.gripHeight).toBeGreaterThan(0);
      expect(drawn.gripOpacity).toBeGreaterThan(0);
      expect(drawn.gripColour).not.toBe(drawn.stripColour);
      expect(drawn.stripWidth).toBe("6px");
    }

    const shoot = async (moment: "before" | "after") => {
      const name = `panel-resizers-1440x900-${theme}-${moment}.png`;
      const path = test.info().outputPath(name);
      await page.screenshot({ path });
      await test.info().attach(name, { path, contentType: "image/png" });
    };
    const before = await widthOf(page, RIGHT);
    await shoot("before");
    await dragBy(page, RIGHT, -200);
    expect(await widthOf(page, RIGHT)).toBeGreaterThan(before);
    await shoot("after");
  }
});

test("S60 right panel stays within 280px and 60% of the viewport, width restored on reload @panel-resizer-limits", async ({ page }) => {
  await open(page);
  const handle = page.getByTestId(RIGHT.id);
  const storageKey = "specEditor.panelRightWidth";
  const storedWidth = () => page.evaluate((key) => localStorage.getItem(key), storageKey);

  // Sample the first animation frame containing the panel after each reload.
  await page.addInitScript(() => {
    const observer = new MutationObserver(() => {
      const panel = document.querySelector<HTMLElement>(".panel-right");
      if (!panel) return;
      observer.disconnect();
      requestAnimationFrame(() => {
        document.documentElement.dataset.firstRightPanelWidth = String(panel.getBoundingClientRect().width);
      });
    });
    observer.observe(document, { childList: true, subtree: true });
  });
  const reloadPanel = async (expected: number) => {
    await page.reload({ waitUntil: "load" });
    // COM-2323 keeps MOD-1 selected with the panel closed after reload.
    await expect(page).toHaveURL(/[?&]element=MOD-1(&|$)/);
    await selectFromElementTree(page, "MOD-1");
    await expect(page).not.toHaveURL(/[?&]element=/);
    await showRightPanel(page);
    await expect(page.locator("html")).toHaveAttribute("data-first-right-panel-width", String(expected));
    expect(await widthOf(page, RIGHT)).toBe(expected);
  };

  await dragBy(page, RIGHT, 2000);
  expect(await widthOf(page, RIGHT)).toBe(RIGHT.min);
  await dragBy(page, RIGHT, -2000);
  expect(await widthOf(page, RIGHT)).toBe(RIGHT.max);

  await handle.press("Home");
  await handle.press("ArrowRight");
  expect(await widthOf(page, RIGHT)).toBe(RIGHT.min);
  await expect.poll(storedWidth).toBe(String(RIGHT.min));
  // A fractional viewport cap must never be rounded above 60%.
  await page.setViewportSize({ ...VIEWPORT, width: 1441 });
  await handle.press("End");
  await handle.press("ArrowLeft");
  expect(await widthOf(page, RIGHT)).toBe(RIGHT.max);
  await expect.poll(storedWidth).toBe(String(RIGHT.max));

  await handle.dblclick();
  await dragBy(page, RIGHT, -120);
  const dragged = await widthOf(page, RIGHT);
  expect(Math.abs(dragged - (RIGHT.def + 120))).toBeLessThanOrEqual(1);
  await expect.poll(storedWidth).toBe(String(dragged));

  await reloadPanel(dragged);
  for (const [raw, expected] of [["1", RIGHT.min], ["9999", RIGHT.max]] as const) {
    await page.evaluate(({ key, raw }) => localStorage.setItem(key, raw), { key: storageKey, raw });
    await reloadPanel(expected);
  }
  await handle.dblclick();
  expect(await widthOf(page, RIGHT)).toBe(RIGHT.def);
  await expect.poll(storedWidth).toBe(String(RIGHT.def));
});
