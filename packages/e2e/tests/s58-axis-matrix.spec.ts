import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { OSS_ELEMENT_VIEW_AXES, openElementViewByUrl, openView } from "./helpers.js";
import AxeBuilder from "@axe-core/playwright";
import { captureAxisLayout, checkAxisGeometry, checkAxisKeyboard, checkAxisPointer } from "./axis-matrix-checks.js";

/**
 * S58 — AxisMatrix tiles (WID-012): equal-width bordered tiles, light hover
 * matching the header buttons, held state, collapse below 900 px, and
 * screenshots in both themes.
 *
 * The "inbox tile" tests cover the Inbox tile on top of column 1: its place
 * and count (CON-103), the Owner Inbox it opens as the only Inbox entry point
 * (CON-104) and its exclusion from the time axis (CON-105).
 *
 * @implements CON-071
 * @implements WID-012
 * @implements CON-103
 * @implements CON-104
 * @implements CON-105
 * @implements CON-075
 * @implements CON-123
 * @implements CON-124
 * @implements CON-133
 */
const matrix = (page: Page) => page.locator('[data-spec-id="WID-012"]');
const headerBtn = (page: Page) => page.locator('[data-spec-id="WID-107"]');
const THEMES = ["dark", "light"] as const;

test("s58-axis-matrix CON-130 CON-133 named axis tablists, geometry and keyboard semantics across layouts", async ({ page }) => {
  for (const [width, height] of [[1440, 900], [860, 700], [768, 1024], [1024, 768]] as const) {
    await open(page, "dark", width, height);
    const matrixRoot = matrix(page);
    const path = page.getByTestId("axis-path");
    if (width < 900) {
      await expect(path).toHaveAttribute("aria-expanded", "false");
      await expect(matrixRoot.getByTestId("axis-time-design")).toBeHidden();
      const collapsed = await new AxeBuilder({ page }).include('[data-spec-id="WID-012"]').analyze();
      expect(collapsed.violations.filter(v => ["aria-required-parent", "aria-required-children"].includes(v.id))).toEqual([]);
      await checkAxisGeometry(page, false);
      await captureAxisLayout(page, `aria-matrix-${width}x${height}-collapsed`);
      await path.focus();
      await page.keyboard.press("Enter");
      await expect(path).toHaveAttribute("aria-expanded", "true");
    }
    const inbox = matrixRoot.getByTestId("axis-inbox-tile");
    await expect(inbox).toHaveAttribute("role", "tab");
    await expect(matrixRoot.getByRole("tablist", { name: "Inbox", exact: true }).getByRole("tab")).toHaveCount(1);
    await expect(matrixRoot.getByTestId("axis-switcher-time").getByTestId("axis-inbox-tile")).toHaveCount(0);
    const axe = await new AxeBuilder({ page }).include('[data-spec-id="WID-012"]').analyze();
    expect(axe.violations.filter(v => ["aria-required-parent", "aria-required-children"].includes(v.id))).toEqual([]);
    await checkAxisGeometry(page, true);
    await checkAxisKeyboard(page);
    await captureAxisLayout(page, `aria-matrix-${width}x${height}-expanded`);
    if (width < 900) {
      await path.focus();
      await page.keyboard.press("Space");
      await expect(path).toHaveAttribute("aria-expanded", "false");
      await expect(path).toBeFocused();
      await checkAxisGeometry(page, false);
      // Pointer activation must reach the same uncovered path target.
      await path.click();
      await expect(path).toHaveAttribute("aria-expanded", "true");
      await path.click();
      await expect(path).toHaveAttribute("aria-expanded", "false");
    }
  }
});

async function setTheme(page: Page, theme: (typeof THEMES)[number]): Promise<void> {
  await page.evaluate((t) => {
    localStorage.setItem("theme", t);
    document.documentElement.setAttribute("data-theme", t);
  }, theme);
}

async function open(page: Page, theme: (typeof THEMES)[number], w = 1440, h = 900): Promise<void> {
  await page.setViewportSize({ width: w, height: h });
  await openView(page, "diagram");
  await setTheme(page, theme);
  if (w < 900) {
    await page.locator(".sidebar-drawer-toggle").click();
  }
  await matrix(page).waitFor({ state: "visible" });
}

/** @implements CON-071 @implements CON-133 — real touch targets in the tablet drawer. */
test.describe("s58-axis-matrix CON-133 touch drawer", () => {
  test.use({ hasTouch: true });

  for (const [width, height] of [[860, 700], [768, 1024]] as const) {
    test(`44px targets and path activation ${width}x${height}`, async ({ page }) => {
      for (const theme of THEMES) {
        await open(page, theme, width, height);
        expect(await page.evaluate(() => matchMedia("(pointer: coarse)").matches)).toBe(true);
        const path = page.getByTestId("axis-path");
        await checkAxisGeometry(page, false);
        await captureAxisLayout(page, `touch-${width}x${height}-${theme}-collapsed`);
        await path.tap();
        await expect(path).toHaveAttribute("aria-expanded", "true");
        await checkAxisGeometry(page, true);
        await checkAxisKeyboard(page);
        await matrix(page).getByTestId("axis-media-dynamic").tap();
        await checkAxisGeometry(page, true);
        await captureAxisLayout(page, `touch-${width}x${height}-${theme}-expanded`);
        await path.tap();
        await expect(path).toHaveAttribute("aria-expanded", "false");
        await checkAxisGeometry(page, false);
        await page.locator(".sidebar-drawer-toggle").tap();
        await expect(matrix(page)).toBeHidden();
      }
    });
  }
});

const bg = (page: Page, sel: string) =>
  page.locator(sel).first().evaluate((el) => getComputedStyle(el).backgroundColor);

for (const [w, h] of [[1440, 900], [1280, 720]] as const) {
  test(`s58-axis-matrix tiles ${w}x${h}`, async ({ page }) => {
    await open(page, "dark", w, h);
    for (const theme of THEMES) {
      await setTheme(page, theme);
      const cols = await matrix(page).evaluate((root) =>
        [1, 2, 3].map((c) =>
          Array.from(root.querySelectorAll<HTMLElement>(`[data-axis-cell="${c}"]`)).map((el) => {
            const r = el.getBoundingClientRect();
            return { x: r.x, y: r.y, w: r.width, h: r.height, deco: getComputedStyle(el).textDecorationLine };
          }),
        ),
      );
      for (const col of cols) {
        expect(col.length).toBeGreaterThan(0);
        for (const t of col) {
          expect(t.w).toBeGreaterThanOrEqual(44);
          expect(t.h).toBeGreaterThanOrEqual(32);
          expect(t.deco).toBe("none");
          expect(Math.abs(t.w - cols[0][0].w), "every column shares the matrix tile width").toBeLessThanOrEqual(1);
        }
        for (let i = 1; i < col.length; i++) {
          expect(Math.abs(col[i].y - (col[i - 1].y + col[i - 1].h) - 8)).toBeLessThanOrEqual(1);
        }
      }
      await matrix(page).screenshot({ path: test.info().outputPath(`matrix-${w}x${h}-${theme}.png`) });
      await test.info().attach(`matrix-${w}x${h}-${theme}`, {
        path: test.info().outputPath(`matrix-${w}x${h}-${theme}.png`),
        contentType: "image/png",
      });
    }
  });
}

test("s58-axis-matrix hover", async ({ page }) => {
  for (const theme of THEMES) {
    await open(page, theme);
    const cells = matrix(page).locator("[data-axis-cell]:not(:disabled)");
    const n = await cells.count();
    await headerBtn(page).hover();
    const header = await headerBtn(page).evaluate((el) => getComputedStyle(el).backgroundColor);
    for (let i = 0; i < n; i++) {
      const cell = cells.nth(i);
      if ((await cell.getAttribute("aria-selected")) === "true") continue;
      const rest = await cell.evaluate((el) => getComputedStyle(el).backgroundColor);
      await cell.hover();
      const hov = await cell.evaluate((el) => getComputedStyle(el).backgroundColor);
      expect(hov).not.toBe(rest);
      expect(hov).toBe(header);
    }
  }
});

test("s58-axis-matrix hover vs held", async ({ page }) => {
  for (const theme of THEMES) {
    await open(page, theme);
    const idle = matrix(page).locator('[data-axis-cell="1"][aria-selected="false"]').first();
    const active = matrix(page).locator('[data-axis-cell="1"][aria-selected="true"]').first();
    const colour = (l: typeof idle) => l.evaluate((el) => getComputedStyle(el).backgroundColor);
    const rest = await colour(idle);
    const activeBg = await colour(active);
    await headerBtn(page).hover();
    const header = await headerBtn(page).evaluate((el) => getComputedStyle(el).backgroundColor);
    const box = (await idle.boundingBox())!;
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    const hovered = await colour(idle);
    expect(hovered).toBe(header);
    expect(hovered).not.toBe(rest);
    expect(hovered).not.toBe(activeBg);
    await page.mouse.down();
    const held = await colour(idle);
    await page.mouse.up();
    expect(held).not.toBe(hovered);
  }
});

test("s58-axis-matrix collapse", async ({ page }) => {
  await open(page, "dark", 860, 700);
  const chips = matrix(page).locator(".axis-switcher-path .axis-chip");
  await expect(chips).toHaveCount(3);
  const ys = await chips.evaluateAll((els) => els.map((e) => Math.round(e.getBoundingClientRect().y)));
  expect(new Set(ys).size).toBe(1);
  await expect(matrix(page).locator("[data-axis-cell]").first()).toBeHidden();
  await matrix(page).locator('[data-testid="axis-path"]').click();
  // 3 tiles in column 1 (Inbox, Design, Run — CON-103) + 3 media + the pair's views.
  // Follows CON-071: an empty view slot draws no tile, so column 3 holds only
  // the views registered on the pair, and every tile drawn is shown.
  await expect(matrix(page).locator('[data-axis-cell="1"]:visible')).toHaveCount(3);
  await expect(matrix(page).locator('[data-axis-cell="2"]:visible')).toHaveCount(3);
  const views = await matrix(page).locator('[data-axis-cell="3"]').count();
  expect(views).toBeGreaterThan(0);
  await expect(matrix(page).locator("[data-axis-cell]:visible")).toHaveCount(6 + views);
});

test("s58-axis-matrix screenshots rest hover selection", async ({ page }) => {
  for (const theme of THEMES) {
    await open(page, theme);
    const shot = async (name: string) => {
      const p = test.info().outputPath(`matrix-${name}-${theme}.png`);
      await matrix(page).screenshot({ path: p });
      await test.info().attach(`matrix-${name}-${theme}`, { path: p, contentType: "image/png" });
    };
    await page.mouse.move(0, 400);
    await shot("rest");
    await matrix(page).locator('[data-axis-cell="1"][aria-selected="false"]').first().hover();
    await shot("hover");
    await page.getByRole("tab", { name: "Design" }).click();
    await matrix(page).locator('[data-testid="axis-media-dynamic"]').click();
    await matrix(page).getByRole("tab", { name: "Delivery" }).click();
    await page.mouse.move(0, 400);
    await shot("selection");
  }
});

const inboxTile = (page: Page) => matrix(page).locator('[data-testid="axis-inbox-tile"]');

/** Answers the `inbox` feed request at /mcp with fixed counts; resolves how often it was asked. */
async function stubInboxFeed(page: Page, owner: number, team: number): Promise<() => number> {
  let asked = 0;
  const questions = Array.from({ length: team }, (_, i) => ({
    id: `Q-S58-TEAM-${i + 1}`,
    question: `[team:delivery] Team question ${i + 1}?`,
    title: `[team:delivery] Team question ${i + 1}?`,
    status: "open",
    audience: "team",
    agent: "analyst",
    timestamp: "2026-01-01T10:00:00.000Z",
  }));
  await page.unroute("**/mcp");
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "inbox") return route.continue();
    asked += 1;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: {
          content: [
            {
              type: "text",
              text: JSON.stringify({ open_count: owner + team, open_count_owner: owner, open_count_team: team, questions }),
            },
          ],
        },
      }),
    });
  });
  return () => asked;
}

test("s58-axis-matrix inbox tile order and count", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await stubInboxFeed(page, 2, 7);
  await openElementViewByUrl(page, { time: "design", media: "text" });
  await matrix(page).waitFor({ state: "visible" });
  const column = matrix(page).locator('[data-axis-cell="1"]');
  await expect(column).toHaveCount(3);
  const tiles = await column.evaluateAll((els) =>
    els.map((el) => ({ id: el.getAttribute("data-testid"), y: el.getBoundingClientRect().y })),
  );
  expect(tiles.map((t) => t.id)).toEqual(["axis-inbox-tile", "axis-time-design", "axis-time-run"]);
  expect(tiles[0].y).toBeLessThan(tiles[1].y);
  expect(tiles[1].y).toBeLessThan(tiles[2].y);
  // open_count_owner, not the 7 team questions of the same answer
  await expect(inboxTile(page).locator('[data-testid="axis-inbox-count"]')).toHaveText("2");
  const shot = test.info().outputPath("matrix-inbox-tile-count.png");
  await page.screenshot({ path: shot });
  await test.info().attach("matrix-inbox-tile-count", { path: shot, contentType: "image/png" });

  const asked = await stubInboxFeed(page, 0, 7);
  await openElementViewByUrl(page, { time: "design", media: "text" });
  await expect.poll(asked).toBeGreaterThan(0);
  await expect(inboxTile(page)).toBeVisible();
  await expect(matrix(page).locator('[data-axis-cell="1"]').first()).toHaveAttribute("data-testid", "axis-inbox-tile");
  await expect(inboxTile(page).locator('[data-testid="axis-inbox-count"]')).toHaveCount(0);
});

/** @implements CON-134 @implements CON-069 */
test("s58-axis-matrix inbox hides unavailable cells and selects Text @axis-matrix", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "dynamic", view: "interaction" });
  const root = matrix(page);
  const media = (id: string) => root.getByTestId(`axis-media-${id}`);
  await expect(media("image")).toBeVisible();
  await expect(media("dynamic")).toHaveAttribute("aria-selected", "true");
  await inboxTile(page).click();
  await expect(page.locator('[data-testid="view-inbox"]').first()).toBeVisible();
  await expect(inboxTile(page)).toHaveAttribute("aria-selected", "true");
  for (const id of ["image", "dynamic"]) {
    await expect(media(id)).toHaveCount(0);
    const hidden = root.locator(`[data-axis-hidden="${id}"]`);
    await expect(hidden).toBeHidden();
    await expect(hidden).toHaveAttribute("aria-hidden", "true");
    expect(await hidden.evaluate((el) => {
      (el as HTMLElement).focus();
      return document.activeElement === el;
    }), `${id} placeholder cannot receive focus`).toBe(false);
    expect(await hidden.evaluate((el) => {
      const r = el.getBoundingClientRect();
      return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)
        ?.closest("[data-axis-column]") != null;
    }), `${id} placeholder is excluded from stroke hit testing`).toBe(false);
  }
  await expect(root.getByTestId("axis-switcher-media").getByRole("tab")).toHaveCount(1);
  await expect(media("text")).toHaveAttribute("aria-selected", "true");
  await expect(media("text")).toHaveClass(/active/);
  await expect(root.getByTestId("axis-switcher-view").getByRole("tab")).toHaveCount(0);
  await inboxTile(page).focus();
  await page.keyboard.press("Tab");
  await expect(media("text")).toBeFocused();
  for (const key of ["ArrowDown", "ArrowUp", "w", "e", "Enter"]) {
    await page.keyboard.press(key);
    await expect(media("text")).toBeFocused();
    await expect(inboxTile(page)).toHaveAttribute("aria-selected", "true");
    await expect(media("text")).toHaveAttribute("aria-selected", "true");
  }
});

/**
 * Real-browser tile widths across all three columns at 1440x900:
 * identical in Design × Graph, Run × Text and with the Inbox open, with a screenshot of each state.
 *
 * The describe title is the CON-134#AC-6 grep; the test title is the CON-071#AC-20 grep.
 *
 * @implements CON-134
 * @implements CON-071
 */
test.describe("s58-axis-matrix real column widths", () => {
test("s58-axis-matrix equal tile width in Design x Graph, Run x Text and Inbox @axis-matrix", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const root = matrix(page);
  const capture = async (state: string) => {
    await page.evaluate(() => document.fonts.ready);
    await page.mouse.move(500, 850);
    const { geometry, labelsFit } = await root.evaluate((root) => {
      const box = (el: Element) => {
        const { x, y, width, height } = el.getBoundingClientRect();
        return { x, y, width, height };
      };
      return {
        geometry: {
          matrix: box(root),
          // The three columns and the named Inbox/Time subgroups have geometry.
          groups: [...root.querySelectorAll(":scope > .axis-switcher-group, [role=tablist][aria-label=Inbox], [data-testid=axis-switcher-time]")].map((group) => ({
            name: group.getAttribute("data-testid") ?? group.getAttribute("aria-label") ?? "time-and-inbox",
            box: box(group),
            rows: [...group.querySelectorAll("[data-axis-cell], [data-axis-hidden]")].map(box),
          })),
        },
        labelsFit: [...root.querySelectorAll<HTMLElement>(".section-tab")]
          .every((el) => el.scrollWidth <= el.clientWidth + 1),
      };
    });
    // Capture before assertions so a width regression retains the broken state.
    const screenshot = testInfo.outputPath(`matrix-widths-${state}.png`);
    await page.screenshot({ path: screenshot });
    await testInfo.attach(`matrix-widths-${state}`, { path: screenshot, contentType: "image/png" });
    await testInfo.attach(`matrix-widths-${state}-geometry`, {
      body: JSON.stringify(geometry, null, 2), contentType: "application/json",
    });
    expect(labelsFit, `${state}: every registered label fits its column`).toBe(true);
    expect(geometry.groups).toHaveLength(5);
    for (const group of geometry.groups) {
      expect(group.box.width, `${state}: ${group.name} retains a full tile width`).toBeGreaterThanOrEqual(44);
      expect(group.rows.length).toBeGreaterThan(0);
      for (const row of group.rows) {
        expect(row.width, `${state}: tiles fill ${group.name}`).toBe(group.box.width);
        expect(row.height, `${state}: rows retain their height`).toBe(32);
      }
    }
    // CON-071: one width for every visible tile of the matrix, in every column.
    const widths = await root.locator("[data-axis-cell]:visible").evaluateAll((els) =>
      els.map((el) => el.getBoundingClientRect().width));
    expect(widths.length).toBeGreaterThan(0);
    expect(new Set(widths).size, `${state}: all tiles share one width (${widths.join(",")})`).toBe(1);
    for (const group of geometry.groups) {
      expect(group.box.width, `${state}: every group reserves the common tile width`).toBe(widths[0]);
    }
    return geometry;
  };

  await openElementViewByUrl(page, { time: "design", media: "image" });
  await setTheme(page, "dark");
  await expect(root.getByTestId("axis-time-design")).toHaveAttribute("aria-selected", "true");
  await expect(root.getByRole("tab", { name: "Graph", exact: true })).toHaveAttribute("aria-selected", "true");
  const view = root.getByTestId("axis-switcher-view");
  await expect(view.getByRole("tab", { selected: true })).toBeVisible();
  const baseline = await capture("design-graph");

  await root.getByTestId("axis-time-run").click();
  await root.getByTestId("axis-media-text").click();
  await expect(root.getByTestId("axis-media-text")).toHaveAttribute("aria-selected", "true");
  await expect(root.getByTestId("axis-time-run")).toHaveAttribute("aria-selected", "true");
  await expect(root.getByTestId("axis-view-run-log")).toHaveAttribute("aria-selected", "true");
  const run = await capture("run-text");

  await inboxTile(page).click();
  await expect(page.locator('[data-testid="view-inbox"]').first()).toBeVisible();
  await expect(inboxTile(page)).toHaveAttribute("aria-selected", "true");
  await expect(root.getByTestId("axis-media-text")).toHaveAttribute("aria-selected", "true");
  await expect(root.getByTestId("axis-media-image")).toHaveCount(0);
  await expect(root.getByTestId("axis-media-dynamic")).toHaveCount(0);
  await expect(view.getByRole("tab")).toHaveCount(0);
  const inbox = await capture("inbox");
  expect(run, "Run × Text preserves every group and tile box").toEqual(baseline);
  expect(inbox, "Inbox preserves every group and tile box, including all empty view slots").toEqual(baseline);
});
});

/**
 * Inbox open at 1440x900: Graph and Dynamic are hidden, Text is selected, and the column-3
 * positions without a view draw no tile, border or background yet keep their place.
 *
 * @implements CON-134
 * @implements CON-071
 */
test("s58-axis-matrix empty view slot with Inbox open @axis-matrix", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const root = matrix(page);
  const view = root.getByTestId("axis-switcher-view");
  const tiles = () => root.locator("[data-axis-cell]:visible").evaluateAll((els) =>
    els.map((el) => {
      const { x, y, width, height } = el.getBoundingClientRect();
      return { id: el.getAttribute("data-testid"), x, y, width, height };
    }));
  await openElementViewByUrl(page, { time: "design", media: "image" });
  await setTheme(page, "dark");
  await page.evaluate(() => document.fonts.ready);
  await expect(root.getByRole("tab", { name: "Graph", exact: true })).toHaveAttribute("aria-selected", "true");
  await expect(root.getByTestId("axis-media-dynamic")).toBeVisible();
  await expect(view.getByRole("tab", { selected: true })).toBeVisible();
  // Include positions that are already empty in Design × Graph. The number of
  // registered views may be smaller than the number of reserved grid rows.
  const slots = () => view.locator("[data-axis-cell], [data-axis-hidden^='slot-']").evaluateAll((els) =>
    els.map((el) => {
      const { x, y, width, height } = el.getBoundingClientRect();
      return { x, y, width, height };
    }).sort((a, b) => a.y - b.y));
  const before = await tiles();
  const slotsBefore = await slots();
  expect(slotsBefore.length).toBeGreaterThan(0);
  const viewBefore = await view.boundingBox();

  await inboxTile(page).click();
  await expect(page.locator('[data-testid="view-inbox"]').first()).toBeVisible();
  await expect(inboxTile(page)).toHaveAttribute("aria-selected", "true");
  await expect(root.getByTestId("axis-media-image")).toHaveCount(0);
  await expect(root.getByTestId("axis-media-dynamic")).toHaveCount(0);
  await expect(root.getByTestId("axis-media-text")).toHaveAttribute("aria-selected", "true");
  await page.mouse.move(500, 850);
  const shot = testInfo.outputPath("matrix-inbox-empty-view-slot.png");
  await page.screenshot({ path: shot });
  await testInfo.attach("matrix-inbox-empty-view-slot", { path: shot, contentType: "image/png" });

  // Check the column itself as well as its slots: a border or background on
  // the group would still paint even when every placeholder is invisible.
  await expect(view.locator("[data-axis-cell]")).toHaveCount(0);
  await expect(view.getByRole("tab")).toHaveCount(0);
  await expect(view.locator(":scope > :visible")).toHaveCount(0);
  await expect(view).toHaveCSS("background-color", "rgba(0, 0, 0, 0)");
  await expect(view).toHaveCSS("background-image", "none");
  await expect(view).toHaveCSS("box-shadow", "none");
  for (const side of ["top", "right", "bottom", "left"]) {
    await expect(view).toHaveCSS(`border-${side}-width`, "0px");
  }
  const placeholders = view.locator("[data-axis-hidden^='slot-']");
  await expect(placeholders).toHaveCount(slotsBefore.length);
  for (const placeholder of await placeholders.all()) {
    await expect(placeholder).toBeHidden();
    await expect(placeholder).toHaveAttribute("aria-hidden", "true");
    expect(await placeholder.evaluate((el) => {
      (el as HTMLElement).focus();
      return document.activeElement === el;
    }), "an empty view slot cannot receive focus").toBe(false);
  }
  const slotsAfter = await slots();
  expect(slotsAfter, "empty view slots retain their x, y, width and height").toEqual(slotsBefore);
  expect(await view.boundingBox(), "the empty view column retains its complete box").toEqual(viewBefore);

  const after = await tiles();
  expect(after.map((t) => t.id)).toEqual([
    "axis-inbox-tile", "axis-time-design", "axis-time-run", "axis-media-text",
  ]);
  expect(after, "all remaining tiles retain their x, y, width and height").toEqual(
    before.filter((t) => t.id && !/^axis-(media-(image|dynamic)|view-)/.test(t.id)),
  );
  await testInfo.attach("matrix-inbox-empty-view-slot-geometry", {
    body: JSON.stringify({ before, after, slotsBefore, slotsAfter }, null, 2), contentType: "application/json",
  });
});

test("s58-axis-matrix inbox tile opens inbox", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await stubInboxFeed(page, 2, 0);
  for (const { time, media } of OSS_ELEMENT_VIEW_AXES) {
    await openElementViewByUrl(page, { time, media });
    await expect(inboxTile(page)).toBeVisible();
    // the tile is the only Inbox entry point: no button and no badge outside WID-012
    await expect(page.locator(".appbar-inbox-badge, .appbar-inbox-badge-count")).toHaveCount(0);
    await expect(page.locator('[data-testid="axis-inbox-count"]')).toHaveCount(1);
    await expect(page.locator('header [data-testid="axis-inbox-count"]:not([data-spec-id="WID-012"] *)')).toHaveCount(0);
    await expect(page.locator("header").getByRole("button", { name: /inbox/i })).toHaveCount(0);
    await inboxTile(page).click();
    await expect(page.locator('[data-testid="view-inbox"]').first()).toBeVisible();
  }
});

test("SRC-BUG-534 Run × Text routes to Log across click, stroke, accelerator, reload and Back", async ({ page }) => {
  await open(page, "dark");
  const timeRun = matrix(page).getByTestId("axis-time-run");
  const mediaText = matrix(page).getByTestId("axis-media-text");
  const runLog = matrix(page).getByTestId("axis-view-run-log");

  await timeRun.click();
  // Switching Time preserves Text; Events belongs to Run × Dynamic.
  await expect(runLog).toHaveAttribute("aria-selected", "true");
  await mediaText.click();
  await expect(runLog).toHaveAttribute("aria-selected", "true");
  await expect(page).toHaveURL(/time=run.*media=text.*view=run-log/);
  await page.reload();
  await expect(matrix(page).getByTestId("axis-view-run-log")).toHaveAttribute("aria-selected", "true");

  await openView(page, "diagram");
  await timeRun.click();
  const a = await timeRun.boundingBox();
  const b = await mediaText.boundingBox();
  if (!a || !b) throw new Error("Axis cells are not visible");
  await page.mouse.move(a.x + a.width / 2, a.y + a.height / 2);
  await page.mouse.down();
  await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2, { steps: 8 });
  await page.mouse.up();
  await expect(matrix(page).getByTestId("axis-view-run-log")).toHaveAttribute("aria-selected", "true");

  await openView(page, "diagram");
  await timeRun.focus();
  await page.keyboard.press("2");
  await mediaText.focus();
  await page.keyboard.press("q");
  await expect(matrix(page).getByTestId("axis-view-run-log")).toHaveAttribute("aria-selected", "true");

  await openElementViewByUrl(page, { time: "design", media: "text", view: "diagram" });
  await expect(matrix(page).getByTestId("axis-time-run")).toBeVisible();
  await matrix(page).getByTestId("axis-time-run").click();
  await page.goBack();
  await expect(page).toHaveURL(/time=design.*media=text/);
});

test("s58-axis-matrix inbox tile no arrows", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "text" });
  const arrows = matrix(page).locator('[data-testid="axis-press-arrows"] path[marker-end]');
  const arrowPaths = () => arrows.evaluateAll((els) => els.map((el) => el.getAttribute("d")));
  const column3 = () =>
    matrix(page).locator('[data-axis-cell="3"]').evaluateAll((els) => els.map((el) => el.getAttribute("data-testid")));
  const centre = async (testId: string) => {
    const box = (await matrix(page).locator(`[data-testid="${testId}"]`).boundingBox())!;
    return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  };
  const inbox = await centre("axis-inbox-tile");
  const design = await centre("axis-time-design");

  // a hold on Design moved over Inbox keeps Design's arrows and column 3
  await page.mouse.move(design.x, design.y);
  await page.mouse.down();
  await expect(arrows).not.toHaveCount(0);
  const heldArrows = await arrowPaths();
  const heldColumn3 = await column3();
  await page.mouse.move(inbox.x, inbox.y, { steps: 8 });
  expect(await arrowPaths()).toEqual(heldArrows);
  expect(await column3()).toEqual(heldColumn3);
  await expect(matrix(page).locator('[data-testid="axis-time-design"]')).toHaveClass(/pressed/);
  await expect(inboxTile(page)).not.toHaveClass(/pressed/);
  await page.mouse.up();
  await expect(matrix(page).locator('[data-testid="axis-time-design"]')).toHaveAttribute("aria-selected", "true");

  // mid-press on the Inbox tile holds 0 arrows
  await page.mouse.move(inbox.x, inbox.y);
  await page.mouse.down();
  await expect(inboxTile(page)).toBeVisible();
  await expect(arrows).toHaveCount(0);
  await page.mouse.up();

  // the tile is not a value of time=: the deep link resolves as before
  await openElementViewByUrl(page, { time: "run", media: "text", view: "inbox" });
  await expect(page.locator('[data-testid="view-inbox"]').first()).toBeVisible();
  // CON-114: Inbox is its own selection, not a Run-axis value.
  await expect(matrix(page).locator('[data-testid="axis-time-run"]')).toHaveAttribute("aria-selected", "false");
  await expect(matrix(page).locator('[data-testid="axis-media-text"]')).toHaveAttribute("aria-selected", "true");
  await expect(inboxTile(page)).toHaveAttribute("aria-selected", "true");
  expect(new URL(page.url()).searchParams.get("time")).toBe("run");
});

test("s58-axis-matrix no header rows, matrix above tree", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openView(page, "diagram");
  await matrix(page).waitFor({ state: "visible" });
  await expect(page.locator(".appbar-shell")).toHaveCount(0);
  await expect(page.locator(".viewbar")).toHaveCount(0);
  const left = (await page.locator(".panel-left").first().boundingBox())!;
  const firstRow = (await page.locator(".main-column > .slim-toolbar").boundingBox())!;
  const m = (await matrix(page).boundingBox())!;
  const tree = (await page.locator('[data-spec-id="WID-014"]').first().boundingBox())!;
  expect(left.y).toBe(0);
  expect(firstRow.y).toBeLessThanOrEqual(8);
  expect(m.y + m.height).toBeLessThanOrEqual(tree.y + 1);
});

test("s58-axis-matrix cells inside viewport and not intercepted", async ({ page }) => {
  for (const [w, h] of [[1280, 720], [1920, 1080]] as const) {
    await page.setViewportSize({ width: w, height: h });
    await openView(page, "diagram");
    await matrix(page).waitFor({ state: "visible" });
    const cells = await matrix(page).evaluate((root) =>
      Array.from(root.querySelectorAll<HTMLElement>("[data-axis-cell]")).map((el) => {
        const r = el.getBoundingClientRect();
        const top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
        return { x: r.x, y: r.y, w: r.width, h: r.height, hit: !!top && (top === el || el.contains(top)) };
      }),
    );
    expect(cells.length).toBeGreaterThan(0);
    for (const c of cells) {
      expect(c.y).toBeGreaterThanOrEqual(8);
      expect(c.x).toBeGreaterThanOrEqual(8);
      expect(c.y + c.h).toBeLessThanOrEqual(h);
      expect(c.x + c.w).toBeLessThanOrEqual(w);
      expect(c.hit).toBe(true);
    }
  }
});

test("s58-axis-matrix height set by tiles", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 720 });
  await openElementViewByUrl(page, { time: "design", media: "image" });
  await matrix(page).waitFor({ state: "visible" });
  const m = await matrix(page).evaluate((root) => {
    const h = (sel: string) => root.querySelector<HTMLElement>(sel)!.getBoundingClientRect().height;
    return {
      root: root.getBoundingClientRect().height,
      cols: [h('[data-testid="axis-switcher-time"]'), h('[data-testid="axis-switcher-media"]'), h('[data-testid="axis-switcher-view"]')],
      shells: document.querySelectorAll(".appbar-shell").length,
    };
  });
  console.log(`matrix height=${m.root} columns=${m.cols.join(",")} appbar-shell=${m.shells}`);
  expect(m.shells).toBe(0);
  expect(Math.abs(m.root - Math.max(...m.cols))).toBeLessThanOrEqual(1);
  expect(m.cols[2]).toBeGreaterThan(m.cols[0]);
  // CON-134: three view slots reserve the same rows as the three media slots.
  expect(m.cols[2]).toBe(m.cols[1]);
});

/**
 * Press-time arrows (CON-077) and the semi-transparent held tile, 1440x900.
 *
 * @implements CON-077
 * @implements WID-012
 */
test("s58-axis-matrix press arrows and held tile", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "text" });
  await matrix(page).waitFor({ state: "visible" });
  const sets = matrix(page).locator('[data-testid="axis-press-arrows"]');
  const arrows = sets.locator("path[marker-end]");
  const shot = async (name: string) => {
    const p = test.info().outputPath(`matrix-${name}.png`);
    await matrix(page).screenshot({ path: p });
    await test.info().attach(`matrix-${name}`, { path: p, contentType: "image/png" });
  };
  const centre = async (testId: string) => {
    const box = (await matrix(page).locator(`[data-testid="${testId}"]`).boundingBox())!;
    return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  };
  const tile = (testId: string) => matrix(page).locator(`[data-testid="${testId}"]`);

  await expect(arrows).toHaveCount(0);
  const media = await centre("axis-media-text");
  await page.mouse.move(media.x, media.y);
  await page.mouse.down();

  // held column-2 tile: semi-transparent, one arrow per column-3 cell, no glyph
  await expect(tile("axis-media-text")).toHaveClass(/pressed/);
  expect(await tile("axis-media-text").evaluate((el) => getComputedStyle(el).opacity)).toBe("0.5");
  await expect(sets).toHaveCount(1);
  const col3 = await matrix(page).locator('[data-axis-cell="3"]:not(:disabled)').count();
  await expect(arrows).toHaveCount(col3);
  expect(col3).toBeGreaterThan(0);
  await shot("press-arrows-column2");

  // moving onto another cell replaces the set: still exactly one
  const time = await centre("axis-time-run");
  await page.mouse.move(time.x, time.y, { steps: 8 });
  await expect(sets).toHaveCount(1);
  await expect(arrows.first()).toBeVisible();
  await shot("press-arrows-moved");

  await page.mouse.up();
  // Follows CON-123: a release keeps only the stroke's path arrows; this stroke
  // went back to column 1, so it has no path and the hint arrows are removed.
  await expect(arrows).toHaveCount(0);
  expect(await tile("axis-media-text").evaluate((el) => getComputedStyle(el).opacity)).toBe("1");

  // a held column-3 tile has no outgoing arrow
  const c3 = matrix(page).locator('[data-axis-cell="3"]:not(:disabled)').first();
  const box = (await c3.boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await expect(arrows).toHaveCount(0); // a new gesture starts from an empty arrow layer
  await shot("press-column3-no-arrows");
  await page.mouse.up();

  // Escape removes the arrows
  await page.mouse.move(media.x, media.y);
  await page.mouse.down();
  await expect(arrows).not.toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(arrows).toHaveCount(0);
  await page.mouse.up();
});

/**
 * CON-100: a held tile's background is semi-transparent so the arrows behind it show
 * through, and no tile keeps the held style after the release. 1440x900.
 *
 * @implements CON-100
 * @implements WID-012
 */
test("s58-axis-matrix held tile is semi-transparent", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "text" });
  await matrix(page).waitFor({ state: "visible" });
  const shot = async (name: string) => {
    const p = test.info().outputPath(`matrix-${name}.png`);
    await matrix(page).screenshot({ path: p });
    await test.info().attach(`matrix-${name}`, { path: p, contentType: "image/png" });
  };
  const alpha = (el: HTMLElement) => {
    const m = getComputedStyle(el).backgroundColor.match(/rgba?\(([^)]+)\)/);
    const parts = m ? m[1].split(/[ ,/]+/).filter(Boolean) : [];
    return parts.length > 3 ? Number(parts[3]) : 1;
  };
  const arrows = matrix(page).locator('[data-testid="axis-press-arrows"] path[marker-end]');
  const held = matrix(page).locator("[data-axis-cell].pressed");
  const tile = matrix(page).locator('[data-testid="axis-time-run"]');

  await page.mouse.move(0, 400);
  await shot("styles-rest");
  const box = (await tile.boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await shot("styles-hover");
  await page.mouse.down();
  await expect(tile).toHaveClass(/pressed/);
  await expect(arrows.first()).toBeVisible();
  expect(await tile.evaluate(alpha)).toBeLessThan(1);
  expect(await tile.evaluate((el) => Number(getComputedStyle(el).opacity))).toBeLessThan(1);
  await shot("styles-held-arrows-visible");
  await page.mouse.up();
  await expect(held).toHaveCount(0);
  await shot("styles-released");
});

type Pt = { x: number; y: number };
type Rect = { x: number; y: number; width: number; height: number };

/** Viewport-space start and end of every press-time arrow in WID-012. */
const pressArrowEnds = (page: Page) =>
  matrix(page)
    .locator('[data-testid="axis-press-arrows"] path[marker-end]')
    .evaluateAll((els) =>
      (els as SVGPathElement[]).map((el) => {
        const m = el.getScreenCTM()!;
        const at = (len: number) => {
          const p = el.getPointAtLength(len).matrixTransform(m);
          return { x: p.x, y: p.y };
        };
        return { d: el.getAttribute("d")!, from: at(0), to: at(el.getTotalLength()) };
      }),
    );
const tileBox = async (page: Page, testId: string): Promise<Rect> =>
  (await matrix(page).locator(`[data-testid="${testId}"]`).boundingBox())!;
const tileIds = (page: Page, selector: string) =>
  matrix(page).locator(selector).evaluateAll((els) => els.map((el) => el.getAttribute("data-testid")!));
const mid = (b: Rect): Pt => ({ x: b.x + b.width / 2, y: b.y + b.height / 2 });
const within = (p: Pt, b: Rect, by: number) =>
  p.x >= b.x - by && p.x <= b.x + b.width + by && p.y >= b.y - by && p.y <= b.y + b.height + by;
// on the tile's border (±2 px): inside the box grown by 2, outside the box shrunk by 2
const onBorder = (p: Pt, b: Rect) => within(p, b, 2) && !within(p, b, -2);
const STRAIGHT = /^M-?[\d.]+ -?[\d.]+ L-?[\d.]+ -?[\d.]+$/;

/**
 * Press-time arrows mid-press on Design, no movement (CON-077 AC-3, AC-6):
 * one straight arrow per media tile, from Design's border to that tile's border.
 *
 * @implements CON-077
 */
test("s58-axis-matrix connectors", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const sets = matrix(page).locator('[data-testid="axis-press-arrows"]');
  const shot = async (name: string) => {
    const p = test.info().outputPath(`matrix-${name}.png`);
    await matrix(page).screenshot({ path: p });
    await test.info().attach(`matrix-${name}`, { path: p, contentType: "image/png" });
  };

  await openElementViewByUrl(page, { time: "design", media: "dynamic", view: "delivery" });
  await matrix(page).waitFor({ state: "visible" });
  await expect(sets).toHaveCount(0);
  await shot("connectors-rest");

  await openElementViewByUrl(page, { time: "design", media: "text" });
  await matrix(page).waitFor({ state: "visible" });
  const design = await tileBox(page, "axis-time-design");
  await page.mouse.move(mid(design).x, mid(design).y);
  await page.mouse.down();
  await expect(sets).toHaveCount(1);
  const mediaIds = await tileIds(page, '[data-axis-column="2"]');
  expect(mediaIds).toHaveLength(3);
  const media = await Promise.all(mediaIds.map((id) => tileBox(page, id)));
  const tiles = await Promise.all((await tileIds(page, "[data-axis-cell]")).map((id) => tileBox(page, id)));
  const arrows = await pressArrowEnds(page);
  expect(arrows).toHaveLength(3);
  for (const a of arrows) {
    expect(a.d).toMatch(STRAIGHT);
    expect(onBorder(a.from, design)).toBe(true);
    expect(media.filter((b) => onBorder(a.to, b))).toHaveLength(1);
    // no end point inside any tile
    for (const b of tiles) for (const p of [a.from, a.to]) expect(within(p, b, -2)).toBe(false);
  }
  // one arrow per media tile
  for (const b of media) expect(arrows.filter((a) => onBorder(a.to, b))).toHaveLength(1);
  await shot("connectors-mid-press");
  await page.mouse.up();
  // Follows CON-123: a release without a stroke path removes the next-column hint arrows.
  await expect(sets.locator("path[marker-end]")).toHaveCount(0);
});

/**
 * One arrow set at a time, from the tile under the held pointer (CON-077 AC-8).
 *
 * @implements CON-077
 * @implements CON-079
 */
test("s58-axis-matrix one arrow set", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "text" });
  await matrix(page).waitFor({ state: "visible" });
  const sets = matrix(page).locator('[data-testid="axis-press-arrows"]');
  const design = await tileBox(page, "axis-time-design");
  const run = await tileBox(page, "axis-time-run");
  const graph = await tileBox(page, "axis-media-image");
  const startsOn = async (b: Rect) => {
    const arrows = await pressArrowEnds(page);
    return arrows.length > 0 && arrows.every((a) => onBorder(a.from, b));
  };

  // hold Design, then hover Run of the same column: only Run's arrows
  await page.mouse.move(mid(design).x, mid(design).y);
  await page.mouse.down();
  await expect.poll(() => startsOn(design)).toBe(true);
  await page.mouse.move(mid(run).x, mid(run).y, { steps: 8 });
  await expect.poll(() => startsOn(run)).toBe(true);
  await expect(sets).toHaveCount(1);
  expect(await pressArrowEnds(page)).toHaveLength((await tileIds(page, '[data-axis-column="2"]')).length);

  // still held from column 1, hover a column-2 tile: that tile's fan-out plus the CON-123 path arrow from the start cell
  await page.mouse.move(mid(graph).x, mid(graph).y, { steps: 8 });
  const fromGraph = async () => (await pressArrowEnds(page)).filter((a) => onBorder(a.from, graph)).length;
  const col3 = await matrix(page).locator('[data-axis-column="3"]').count();
  await expect.poll(fromGraph).toBe(col3);
  await expect(sets).toHaveCount(1);
  const arrows = await pressArrowEnds(page);
  expect(arrows).toHaveLength(col3 + 1);

  await page.mouse.up();
  // CON-123: the final set stays drawn after release
  await expect(sets).toHaveCount(1);
});

/**
 * No arrow of any kind starts on a column-3 tile or lies right of column 3,
 * whichever inactive tile is held (CON-077 AC-9).
 *
 * @implements CON-077
 */
test("s58-axis-matrix no column-3 arrows", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "text" });
  await matrix(page).waitFor({ state: "visible" });
  const sets = matrix(page).locator('[data-testid="axis-press-arrows"]');
  const inactive = await tileIds(page, '[data-axis-column]:not([aria-selected="true"])');
  expect(inactive.length).toBeGreaterThan(0);
  const outside = (await matrix(page).boundingBox())!;

  for (const id of inactive) {
    const tile = matrix(page).locator(`[data-testid="${id}"]`);
    if ((await tile.count()) === 0) continue; // a column-3 tile of a pair that is no longer shown
    const column = await tile.getAttribute("data-axis-column");
    const box = await tileBox(page, id);
    await page.mouse.move(mid(box).x, mid(box).y);
    await page.mouse.down();
    await expect(tile).toHaveClass(column === "3" ? /section-tab/ : /pressed/);
    const column3 = await Promise.all((await tileIds(page, '[data-axis-column="3"]')).map((t) => tileBox(page, t)));
    const arrows = await pressArrowEnds(page);
    if (column === "3") expect(arrows).toHaveLength(0);
    const right = Math.max(...column3.map((b) => b.x + b.width));
    for (const a of arrows) {
      for (const b of column3) expect(within(a.from, b, 2)).toBe(false);
      for (const p of [a.from, a.to]) expect(p.x).toBeLessThanOrEqual(right);
    }
    // the SVG set is the only arrow indicator: no arrow glyph anywhere in the matrix
    expect(await matrix(page).innerText()).not.toMatch(/[←-⇿➡-➿⮕]/);
    await expect(matrix(page).locator('[data-testid="axis-arrows"]')).toHaveCount(0);
    // cancel, and release away from the tile so the hold never becomes a click
    await page.keyboard.press("Escape");
    await page.mouse.move(outside.x + outside.width + 200, outside.y + outside.height + 200);
    await page.mouse.up();
    await expect(sets).toHaveCount(0);
  }
});

/**
 * Held tiles are semi-transparent while the press-time arrows are shown (CON-100 AC-1, AC-2):
 * the tile under the held pointer has an opacity and a background alpha below 1, and no tile
 * keeps the held style once the hold ends. Saves the rest / hover / mid-hold / moved shots.
 *
 * @implements CON-100
 */
test("s58-axis-matrix held opacity", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "text" });
  await matrix(page).waitFor({ state: "visible" });
  const arrows = matrix(page).locator('[data-testid="axis-press-arrows"] path[marker-end]');
  const pressed = matrix(page).locator(".section-tab.pressed");
  const tile = (testId: string) => matrix(page).locator(`[data-testid="${testId}"]`);
  const shot = async (name: string) => {
    const p = test.info().outputPath(`matrix-held-${name}.png`);
    await matrix(page).screenshot({ path: p });
    await test.info().attach(`matrix-held-${name}`, { path: p, contentType: "image/png" });
  };
  // opacity and background alpha of a tile, both 1 for an opaque one
  const look = (testId: string) =>
    tile(testId).evaluate((el) => {
      const s = getComputedStyle(el);
      const rgba = s.backgroundColor.match(/[\d.]+/g)!.map(Number);
      return { opacity: Number(s.opacity), alpha: rgba.length > 3 ? rgba[3] : 1, bg: s.backgroundColor };
    });

  await expect(pressed).toHaveCount(0);
  await shot("rest");

  // pointer over an inactive tile: light hover, opaque tile, no arrows
  const run = await tileBox(page, "axis-time-run");
  await page.mouse.move(mid(run).x, mid(run).y);
  const hovered = await look("axis-time-run");
  expect(hovered.opacity).toBe(1);
  await expect(arrows).toHaveCount(0);
  await shot("hover");

  // mid-hold on the inactive tile: arrows shown, the held tile is semi-transparent
  await page.mouse.down();
  await expect(tile("axis-time-run")).toHaveClass(/pressed/);
  await expect(arrows).not.toHaveCount(0);
  const held = await look("axis-time-run");
  expect(held.opacity).toBeLessThan(1);
  expect(held.alpha).toBeLessThan(1);
  expect(held.bg).not.toBe(hovered.bg);
  expect(held.bg).not.toBe((await look("axis-time-design")).bg);
  await shot("mid-hold");

  // moved onto a tile of another column: that tile is the one held tile now
  const graph = await tileBox(page, "axis-media-image");
  await page.mouse.move(mid(graph).x, mid(graph).y, { steps: 8 });
  await expect(tile("axis-media-image")).toHaveClass(/pressed/);
  await expect(pressed).toHaveCount(1);
  await expect(arrows).not.toHaveCount(0);
  const moved = await look("axis-media-image");
  expect(moved.opacity).toBeLessThan(1);
  expect(moved.alpha).toBeLessThan(1);
  expect(moved.bg).toBe(held.bg);
  await shot("mid-hold-moved");

  // the hold ends: the pressed styling goes (CON-123 keeps the final arrows until the next gesture)
  await page.mouse.up();
  await expect(pressed).toHaveCount(0);
  const opacities = await matrix(page)
    .locator("[data-axis-cell]:not(:disabled)")
    .evaluateAll((els) => els.map((el) => getComputedStyle(el).opacity));
  expect(opacities.length).toBeGreaterThan(0);
  for (const o of opacities) expect(o).toBe("1");
});

test("s58-axis-matrix hover frame", async ({ page }) => {
  for (const theme of THEMES) {
    await open(page, theme);
    const tile = matrix(page).locator('[data-axis-column="1"]:not(.active):not(:disabled)').first();
    const frame = (el: HTMLElement) => getComputedStyle(el).borderTopColor;
    const active = await matrix(page).locator('[data-axis-column="1"].active').first().evaluate(frame);
    const before = await tile.evaluate(frame);
    expect(before).not.toBe(active);
    await tile.hover();
    expect(await tile.evaluate(frame)).toBe(active);
    await page.mouse.move(0, 0);
    await page.keyboard.press("Tab"); // keyboard modality, so :focus-visible applies
    await tile.focus();
    expect(await tile.evaluate(frame)).toBe(active);
  }
});

/**
 * CON-123: path arrows along the stroke's chosen cells stay after release and are
 * cleared by the next press; baselines in both themes.
 *
 * @implements CON-123
 * @implements WID-012
 */
test("s58-axis-matrix stroke path arrows", async ({ page }) => {
  for (const theme of THEMES) {
    await open(page, theme);
    await page.mouse.move(0, 400);
    const arrows = matrix(page).locator('[data-testid="axis-press-arrows"] path[marker-end]');
    const design = mid(await tileBox(page, "axis-time-design"));
    const media = mid(await tileBox(page, "axis-media-image"));
    const view = mid(await matrix(page).locator('[data-axis-cell="3"]:not(:disabled)').first().boundingBox() as Rect);
    await page.mouse.move(design.x, design.y);
    await page.mouse.down();
    await page.mouse.move(media.x, media.y, { steps: 8 });
    await page.mouse.move(view.x, view.y, { steps: 8 });
    await expect(arrows).toHaveCount(2);
    await page.mouse.up();
    await expect(arrows).toHaveCount(2);
    await page.mouse.move(0, 400);
    await expect(matrix(page)).toHaveScreenshot(`axis-matrix-path-arrows-${theme}.png`);
    await page.mouse.move(design.x, design.y);
    await page.mouse.down();
    await expect(arrows).toHaveCount(3);
    await page.mouse.up();
  }
});

/** CON-124: hover and focus-visible frame screenshots in both themes. */
test("s58-axis-matrix hover frame screenshots", async ({ page }) => {
  for (const theme of THEMES) {
    await open(page, theme);
    const tile = matrix(page).locator('[data-axis-column="1"]:not(.active):not(:disabled)').first();
    await tile.hover();
    await expect(matrix(page)).toHaveScreenshot(`axis-matrix-hover-frame-${theme}.png`);
    await page.mouse.move(0, 0);
    await page.keyboard.press("Tab");
    await tile.focus();
    await expect(matrix(page)).toHaveScreenshot(`axis-matrix-focus-frame-${theme}.png`);
  }
});

/** @implements CON-133 — retain both states for visual review even if geometry fails. */
for (const [width, height] of [[860, 700], [768, 1024], [1024, 768], [1440, 900]] as const) {
  test(`s58-axis-matrix drawer screenshots ${width}x${height}`, async ({ page }) => {
    await open(page, "dark", width, height);
    const path = page.getByTestId("axis-path");
    await expect(path).toHaveAttribute("aria-expanded", "false");
    await captureAxisLayout(page, `drawer-${width}x${height}-collapsed`);

    // Expand through the real tablet control. On desktop the path is hidden,
    // and its internal state must leave the permanent matrix layout unchanged.
    if (width >= 900) await page.setViewportSize({ width: 768, height: 1024 });
    await path.click();
    await expect(path).toHaveAttribute("aria-expanded", "true");
    if (width >= 900) await page.setViewportSize({ width, height });
    await captureAxisLayout(page, `drawer-${width}x${height}-expanded`);
    await checkAxisGeometry(page, true);

    if (width < 900) {
      await path.click();
      await expect(path).toHaveAttribute("aria-expanded", "false");
      await checkAxisGeometry(page, false);
    }
  });
}

/** @implements CON-133 — exercise the real matrix through drawer and desktop layouts. */
for (const [width, height] of [[860, 700], [768, 1024]] as const) {
  test(`s58-axis-matrix drawer geometry collapsed and expanded ${width}x${height}`, async ({ page }) => {
    await open(page, "dark", width, height);
    const path = page.getByTestId("axis-path");
    await checkAxisGeometry(page, false);
    await captureAxisLayout(page, `drawer-${width}x${height}-collapsed`);
    // Pointer and keyboard must both operate the uncovered path.
    await path.click();
    await expect(path).toHaveAttribute("aria-expanded", "true");
    await checkAxisGeometry(page, true);
    await captureAxisLayout(page, `drawer-${width}x${height}-expanded`);
    // Exercise both the tall Graph catalog and the long Dynamic labels
    // covered by the SRC-BUG-533 desktop repair in the narrow drawer too.
    for (const media of ["image", "dynamic"] as const) {
      await matrix(page).getByTestId(`axis-media-${media}`).click();
      await checkAxisGeometry(page, true);
      await captureAxisLayout(page, `drawer-${width}x${height}-expanded-${media}`);
    }
    await matrix(page).getByTestId("axis-media-text").click();
    await path.focus();
    await page.keyboard.press("Enter");
    await expect(path).toHaveAttribute("aria-expanded", "false");
    await checkAxisGeometry(page, false);
    await page.keyboard.press("Enter");
    await expect(path).toHaveAttribute("aria-expanded", "true");

    await matrix(page).getByTestId("axis-inbox-tile").click();
    await expect(matrix(page).getByTestId("axis-inbox-tile")).toHaveAttribute("aria-selected", "true");
    await expect(matrix(page).getByTestId("axis-media-text")).toHaveAttribute("aria-selected", "true");
    await checkAxisGeometry(page, true);
    await captureAxisLayout(page, `drawer-${width}x${height}-expanded-inbox-text`);
    await path.click();
    await checkAxisGeometry(page, false);
    await captureAxisLayout(page, `drawer-${width}x${height}-collapsed-inbox-text`);
    await path.click();
    await matrix(page).getByTestId("axis-time-design").click();
    await matrix(page).getByTestId("axis-media-text").click();
    await path.click();
    await checkAxisGeometry(page, false);
    await captureAxisLayout(page, `drawer-${width}x${height}-returned-collapsed`);

    // The header must reserve the actual button height, rather than a fixed
    // spacer that can leave enlarged pointer/focus targets over the path.
    await page.addStyleTag({ content: ".sidebar-drawer-header .sidebar-drawer-toggle { min-height: 72px; }" });
    await checkAxisGeometry(page, false);
    await path.click();
    await checkAxisGeometry(page, true);
    await captureAxisLayout(page, `drawer-${width}x${height}-expanded-tall-close`);
  });

  test(`s58-axis-matrix drawer pointer and keyboard ${width}x${height}`, async ({ page }) => {
    await open(page, "dark", width, height);
    const path = page.getByTestId("axis-path");
    await path.click();
    await checkAxisGeometry(page, true);
    await checkAxisPointer(page);
    await checkAxisKeyboard(page);
    await captureAxisLayout(page, `drawer-${width}x${height}-pointer-keyboard`);
    await path.focus();
    await page.keyboard.press("Space");
    await expect(path).toHaveAttribute("aria-expanded", "false");
    await expect(path).toBeFocused();
    await checkAxisGeometry(page, false);
  });
}

/** @implements CON-133 — rotation preserves the permanent desktop layout (SRC-BUG-533). */
test("s58-axis-matrix drawer rotation and desktop layout", async ({ page }) => {
  const desktops = [[1024, 768], [1440, 900]] as const;
  const layout = () => page.locator(".panel-left, .main-column, .slim-toolbar, .axis-switcher > .axis-switcher-group")
    .evaluateAll(els => els.map(el => {
      const { x, y, width, height } = el.getBoundingClientRect();
      return { x, y, width, height };
    }));
  const baseline = new Map<number, Awaited<ReturnType<typeof layout>>>();
  const path = page.getByTestId("axis-path");
  for (const [width, height] of desktops) {
    await open(page, "dark", width, height);
    await expect(path).toHaveAttribute("aria-expanded", "false");
    await expect(path).toBeHidden();
    await checkAxisGeometry(page, true);
    baseline.set(width, await layout());
    // Desktop always displays the matrix; the path's collapsed state is inert.
    await captureAxisLayout(page, `drawer-${width}x${height}-collapsed`);
  }

  await page.setViewportSize({ width: 768, height: 1024 });
  const toggle = page.locator(".sidebar-drawer-toggle");
  const backdrop = page.locator(".sidebar-drawer-backdrop");
  await expect(toggle).toHaveAccessibleName("Close navigation");
  await expect(backdrop).toBeVisible();
  await checkAxisGeometry(page, false);
  await captureAxisLayout(page, "drawer-rotation-768x1024-collapsed");
  await path.click();
  await checkAxisGeometry(page, true);
  await captureAxisLayout(page, "drawer-rotation-768x1024-expanded");

  for (const [width, height] of desktops) {
    await page.setViewportSize({ width, height });
    await expect(toggle).toBeHidden();
    await expect(backdrop).toHaveCount(0);
    await expect(path).toBeHidden();
    await checkAxisGeometry(page, true);
    const actual = await layout();
    const expected = baseline.get(width)!;
    expect(actual).toHaveLength(expected.length);
    for (let i = 0; i < actual.length; i++) {
      for (const key of ["x", "y", "width", "height"] as const) {
        expect(Math.abs(actual[i][key] - expected[i][key]),
          `${width}px desktop element ${i} keeps its ${key} after drawer expansion`).toBeLessThanOrEqual(2);
      }
    }
    await checkAxisKeyboard(page);
    await captureAxisLayout(page, `drawer-${width}x${height}-expanded`);
    for (const media of ["image", "dynamic"] as const) {
      await matrix(page).getByTestId(`axis-media-${media}`).click();
      await checkAxisGeometry(page, true);
      await captureAxisLayout(page, `drawer-${width}x${height}-expanded-${media}`);
    }
    await matrix(page).getByTestId("axis-media-text").click();
  }

  await page.setViewportSize({ width: 768, height: 1024 });
  await expect(toggle).toBeVisible();
  await expect(backdrop).toBeVisible();
  await expect(path).toHaveAttribute("aria-expanded", "true");
  await checkAxisGeometry(page, true);
  await path.click();
  await checkAxisGeometry(page, false);
  await captureAxisLayout(page, "drawer-rotation-768x1024-returned-collapsed");
});

/** @implements CON-071 @implements CON-134 */
test("s58-axis-matrix equal tile width", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "image" });
  const widths = await matrix(page).evaluate((root) =>
    [...root.querySelectorAll<HTMLElement>("[data-axis-cell]")].map((el) => Math.round(el.getBoundingClientRect().width)));
  expect(widths.length).toBeGreaterThan(3);
  expect(new Set(widths).size, `all tiles share one width: ${widths}`).toBe(1);
});

/** @implements CON-071 @implements CON-134 */
test("s58-axis-matrix empty view slot", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "image" });
  await matrix(page).getByTestId("axis-time-run").click();
  await matrix(page).getByTestId("axis-media-text").click();
  await expect(matrix(page).getByTestId("axis-view-run-log")).toHaveAttribute("aria-selected", "true");
  const view = matrix(page).getByTestId("axis-switcher-view");
  const slots = view.locator('[data-axis-hidden^="slot-"]');
  expect(await slots.count(), "column 3 keeps its empty slots").toBeGreaterThan(0);
  await expect(view.locator("[data-axis-cell]:disabled")).toHaveCount(0);
  const slot = slots.first();
  await expect(slot).toBeHidden();
  await expect(slot).toHaveAttribute("aria-hidden", "true");
  expect((await slot.boundingBox())?.height).toBe(32);
});

/** @implements REQ-262 */
test("s58-axis-matrix diagram view renders on ?time=design&media=text @diagram-text-address", async ({ page }) => {
  await openView(page, "diagram");
  await expect(page).toHaveURL(/time=design.*media=text|media=text.*time=design/);
  const view = page.getByTestId("view-diagram");
  await expect(view).toBeVisible();
  expect((await view.boundingBox())!.height).toBeGreaterThan(0);
});
