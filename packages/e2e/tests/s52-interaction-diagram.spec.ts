import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, selectFromElementTree } from "./helpers.js";

/**
 * S52 — the Interaction tab (WID-012, design × dynamic): lanes and a scenario
 * drawn as steps between the lanes on the fixture project (UI-1/UI-2 lanes,
 * SCN-1 with STP-1 → STP-2), the link rule, the empty description, and the
 * address restoring the same diagram.
 *
 * @implements WID-012
 * @implements WID-097
 * @implements CON-029
 * @implements CON-030
 * @implements CON-031
 * @implements CON-061
 * @implements CON-062
 * @implements CON-063
 * @implements COM-1869
 */
async function openInteraction(page: Page, extra = ""): Promise<void> {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "dynamic", window: "7d" });
  if (extra) {
    const url = new URL(page.url());
    for (const [k, v] of new URLSearchParams(extra)) url.searchParams.set(k, v);
    await page.goto(url.toString(), { waitUntil: "load" });
  }
  await page.locator('[data-testid="interaction-view"]').waitFor({ state: "visible", timeout: 15_000 });
}

async function pickTwoLanesAndScenario(page: Page): Promise<void> {
  const add = page.locator('[data-testid="interaction-add-lane"]');
  await add.selectOption("UI-1");
  await add.selectOption("UI-2");
  // COM-1870: the scenario is chosen in the left tree; there is no scenario dropdown.
  await selectFromElementTree(page, "SCN-1");
}

const diagram = (page: Page) => page.locator('[data-testid="interaction-diagram"]');

test("S52 two lanes and a scenario draw the steps between the lanes @interaction-diagram @req191-interaction", async ({ page }) => {
  await openInteraction(page);
  await pickTwoLanesAndScenario(page);
  await expect(diagram(page).locator("svg")).toBeVisible({ timeout: 15_000 });
  await expect(diagram(page)).toContainText("STP-1");
  // Wait for the adjacent steps panel, which narrows the diagram's viewport.
  await expect(page.getByTestId("scenario-step")).toHaveCount(3);
  await expect(page.getByTestId("element-view-quiet-line")).toBeVisible();
  // REQ-239: the content-sized diagram overflows its viewport under the steps
  // panel, and the sidebar (sized by the registered labels, CON-071) puts its
  // left edge at a sub-pixel offset, so an element shot came out 488 or 489 px
  // wide. Compare a fixed whole-pixel crop inside the diagram's own viewport,
  // which the COM-2081 page padding narrowed to 417 px.
  const shot = { width: 400, height: 148 };
  const box = (await diagram(page).boundingBox())!;
  const viewport = (await page.getByTestId("interaction-viewport").boundingBox())!;
  expect(viewport.x + viewport.width - Math.floor(box.x), "the crop stays inside the diagram's viewport").toBeGreaterThanOrEqual(shot.width);
  expect(box.height, "the crop stays inside the diagram").toBeGreaterThanOrEqual(shot.height);
  await expect(page).toHaveScreenshot("interaction-two-lanes-scenario.png", {
    clip: { x: Math.floor(box.x), y: Math.floor(box.y), ...shot },
    maxDiffPixelRatio: 0.02,
  });
});

test("S52 max hops 0 removes the links that needed a hop @interaction-diagram @interaction-hops", async ({ page }) => {
  await openInteraction(page);
  await pickTwoLanesAndScenario(page);
  await expect(diagram(page)).toContainText("STP-1", { timeout: 15_000 });
  await page.locator('[data-testid="interaction-hops"]').fill("0");
  await expect(diagram(page)).not.toContainText("STP-1");
  await expect(diagram(page)).not.toContainText("STP-2");
  expect(new URL(page.url()).searchParams.get("hops")).toBe("0");
});

test("S52 a scenario is chosen on open without user action, so no description is shown @interaction-diagram @interaction-empty @interaction-scenario-choice", async ({ page }) => {
  await openInteraction(page);
  await expect(page.locator('[data-testid="interaction-scenario"]')).not.toHaveValue("", { timeout: 15_000 });
  await expect(page.locator('[data-testid="interaction-description"]')).toHaveCount(0);
});

test("S52 reloading the address restores the same diagram @interaction-diagram @interaction-address", async ({ page }) => {
  await openInteraction(page);
  await pickTwoLanesAndScenario(page);
  await page.locator('[data-testid="interaction-hops"]').fill("2");
  await expect(diagram(page)).toContainText("STP-1", { timeout: 15_000 });
  const before = new URL(page.url()).searchParams;
  expect(before.get("lanes")).toBe("UI-1,UI-2");
  expect(before.get("scenario")).toBe("SCN-1");
  await page.reload({ waitUntil: "load" });
  await expect(diagram(page)).toContainText("STP-1", { timeout: 15_000 });
  await expect(diagram(page)).toContainText("STP-2");
  await expect(page.locator('[data-testid="interaction-description"]')).toHaveCount(0);
  expect(new URL(page.url()).searchParams.get("lanes")).toBe("UI-1,UI-2");
  expect(new URL(page.url()).searchParams.get("hops")).toBe("2");
  await expect(page.locator('[data-testid="interaction-hops"]')).toHaveValue("2");
});

test("S52 ?element= is the tab's scenario and reload draws the same diagram @interaction-diagram @interaction-address-element @interaction-scenario-from-address @interaction-scenario-choice", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "design", media: "dynamic", window: "7d" });
  await page.locator('[data-testid="interaction-view"]').waitFor({ state: "visible", timeout: 15_000 });
  await expect(page.locator('[data-testid="interaction-scenario"]')).toHaveValue(/\bDSC-029$/u);
  await expect(diagram(page)).toContainText("STP-4", { timeout: 15_000 });
  // No lane was chosen by hand: the lanes come from the scenario's steps.
  expect(await diagram(page).locator("svg rect.actor-top").count()).toBeGreaterThanOrEqual(2);
  const texts = async () => [...new Set((await diagram(page).locator("svg text").allInnerTexts()).map((t) => (t ?? "").trim()).filter(Boolean))].sort();
  const before = await texts();
  await page.reload({ waitUntil: "load" });
  await expect(page.locator('[data-testid="interaction-scenario"]')).toHaveValue(/\bDSC-029$/u);
  await expect(diagram(page)).toContainText("STP-4", { timeout: 15_000 });
  expect(await texts()).toEqual(before);
});

test("S52 default rule is hops 1 with interacts_with and lanes come from the steps @interaction-default-lanes", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "design", media: "dynamic", window: "7d" });
  await page.locator('[data-testid="interaction-view"]').waitFor({ state: "visible", timeout: 15_000 });
  await expect(page.locator('[data-testid="interaction-hops"]')).toHaveValue("1");
  await page.locator('[data-testid="interaction-link-rule"]').click();
  const checked = page.locator('[data-testid="interaction-rel-types"] input:checked');
  await expect(checked).toHaveCount(1);
  await expect(page.locator('[data-testid="interaction-rel-types"] label', { has: page.locator("input:checked") })).toContainText("interacts_with");
  await expect(diagram(page).locator("svg")).toBeVisible({ timeout: 15_000 });
  const before = await diagram(page).innerHTML();
  await page.locator('[data-testid="interaction-add-lane"]').selectOption({ index: 1 });
  await expect.poll(async () => diagram(page).innerHTML(), { timeout: 15_000 }).not.toBe(before);
});

test("S52 the last used scenario is chosen when nothing is selected @interaction-default-scenario @interaction-scenario-last-used @interaction-scenario-choice", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "design", media: "dynamic", window: "7d" });
  await expect(page.locator('[data-testid="interaction-scenario"]')).toHaveValue(/\bDSC-029$/u, { timeout: 15_000 });
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "dynamic", window: "7d" });
  await page.locator('[data-testid="interaction-view"]').waitFor({ state: "visible", timeout: 15_000 });
  await expect(page.locator('[data-testid="interaction-scenario"]')).toHaveValue(/\bDSC-029$/u);
});

test("S52 a scenario without ordered steps shows an explicit empty state @interaction-no-steps @interaction-scenario-choice @req191-interaction", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "DSC-032", time: "design", media: "dynamic", window: "7d" });
  await expect(page.locator('[data-testid="interaction-no-steps"]')).toContainText("DSC-032", { timeout: 15_000 });
  await expect(page.locator('[data-testid="interaction-no-steps"]')).toContainText("no ordered steps");
  await expect(diagram(page)).toHaveCount(0);
});

test("S52 the empty state link is labelled with the scenario id and opens it, no title-labelled messages @interaction-no-steps @interaction-no-steps-link @interaction-scenario-choice", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "DSC-032", time: "design", media: "dynamic", window: "7d" });
  const empty = page.locator('[data-testid="interaction-no-steps"]');
  await expect(empty).toContainText("has no ordered steps", { timeout: 15_000 });
  const link = page.locator('[data-testid="interaction-no-steps-link"]');
  await expect(link).toHaveText("DSC-032");
  await expect(diagram(page)).toHaveCount(0);
  await link.click();
  await expect(page).toHaveURL(/element=DSC-032/);
});

test("S52 selecting another scenario in the tree redraws the diagram @interaction-tree-selection @interaction-scenario-tree-select @interaction-scenario-choice", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "design", media: "dynamic", window: "7d" });
  await expect(page.locator('[data-testid="interaction-scenario"]')).toHaveValue(/\bDSC-029$/u, { timeout: 15_000 });
  await expect(diagram(page)).toContainText("STP-4", { timeout: 15_000 });
  await selectFromElementTree(page, "DSC-032");
  await expect(page.locator('[data-testid="interaction-scenario"]')).toHaveValue(/\bDSC-032$/u, { timeout: 15_000 });
  await expect(page.locator('[data-testid="interaction-no-steps"]')).toContainText("DSC-032");
  await expect(diagram(page)).toHaveCount(0);
});

test("S52 tree selection while open changes the messages @interaction-scenario-tree-select @interaction-scenario-choice", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "design", media: "dynamic", window: "7d" });
  await expect(diagram(page)).toContainText("STP-4", { timeout: 15_000 });
  await selectFromElementTree(page, "DSC-032");
  await expect(page.locator('[data-testid="interaction-scenario"]')).toHaveValue(/\bDSC-032$/u, { timeout: 15_000 });
  // CON-030: DSC-032 has no ordered steps, so the diagram itself is gone.
  await expect(diagram(page).filter({ hasText: "STP-4" })).toHaveCount(0);
});

test("S52 with nothing selected, in the address or stored, a drawable scenario is chosen @interaction-scenario-first @interaction-scenario-choice", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "dynamic", window: "7d" });
  const select = page.locator('[data-testid="interaction-scenario"]');
  await expect(select).not.toHaveValue("", { timeout: 15_000 });
  await expect(select).toHaveValue(/\bDSC-029$/u);
  await expect(diagram(page).locator("svg")).toBeVisible();
});

const transform = (page: Page) => diagram(page).evaluate((n) => (n as HTMLElement).style.transform);

test("S52 toolbar has Fit, − and + and the link rule opens a popover @interaction-viewer", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "design", media: "dynamic", window: "7d" });
  for (const id of ["interaction-scenario", "interaction-add-lane", "interaction-hops", "interaction-link-rule", "interaction-fit", "interaction-zoom-out", "interaction-zoom-in"]) {
    await expect(page.locator(`[data-testid="${id}"]`)).toBeVisible({ timeout: 15_000 });
  }
  await expect(diagram(page).locator("svg")).toBeVisible({ timeout: 15_000 });
  await page.locator('[data-testid="interaction-link-rule"]').click();
  await expect(page.locator('[data-testid="interaction-rel-types"]')).toBeVisible();
});

test("S52 zoom buttons, keys and double-click change and restore the viewport @interaction-viewer @interaction-viewport-keys", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "design", media: "dynamic", window: "7d" });
  await expect(diagram(page).locator("svg")).toBeVisible({ timeout: 15_000 });
  const fitted = await transform(page);
  await page.locator('[data-testid="interaction-zoom-in"]').click();
  const zoomed = await transform(page);
  expect(zoomed).not.toBe(fitted);
  await page.locator('[data-testid="interaction-fit"]').click();
  await expect.poll(() => transform(page)).not.toBe(zoomed);
  const refit = await transform(page);
  const box = (await page.locator('[data-testid="interaction-viewport"]').boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.keyboard.press("+");
  await expect.poll(() => transform(page)).not.toBe(refit);
  await page.keyboard.press("0");
  await expect.poll(() => transform(page)).toBe(refit);
  await page.keyboard.press("-");
  await expect.poll(() => transform(page)).not.toBe(refit);
  // Off the step labels (a click on one opens the step), inside the window.
  const vh = page.viewportSize()!.height;
  await page.mouse.dblclick(box.x + box.width / 2, Math.min(box.y + box.height, vh) - 6);
  await expect.poll(() => transform(page)).toBe(refit);
});

test("S52 ctrl+wheel zooms, the plain wheel does not, and dragging pans @interaction-viewer @interaction-viewport-keys", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "design", media: "dynamic", window: "7d" });
  await expect(diagram(page).locator("svg")).toBeVisible({ timeout: 15_000 });
  const box = (await page.locator('[data-testid="interaction-viewport"]').boundingBox())!;
  const cx = box.x + box.width / 2;
  const cy = box.y + box.height / 2;
  await page.mouse.move(cx, cy);
  const fitted = await transform(page);
  await page.mouse.wheel(0, -300);
  await page.waitForTimeout(200);
  expect(await transform(page)).toBe(fitted);
  await page.keyboard.down("Control");
  await page.mouse.wheel(0, -300);
  await page.keyboard.up("Control");
  await expect.poll(() => transform(page)).not.toBe(fitted);
  const zoomed = await transform(page);
  await page.mouse.down();
  await page.mouse.move(cx + 60, cy + 40, { steps: 5 });
  await page.mouse.up();
  await expect.poll(() => transform(page)).not.toBe(zoomed);
});

test("S52 labels render at 13 px or larger after fit @interaction-viewer", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "design", media: "dynamic", window: "7d" });
  await expect(diagram(page)).toContainText("STP-4", { timeout: 15_000 });
  const smallest = await diagram(page).evaluate((n) => {
    const sizes = [...n.querySelectorAll<SVGTextElement>("svg text")]
      .filter((t) => (t.textContent ?? "").trim() && t.getBoundingClientRect().height > 0)
      .map((t) => parseFloat(getComputedStyle(t).fontSize) * (t.getScreenCTM()?.a ?? 1));
    return Math.min(...sizes);
  });
  expect(smallest).toBeGreaterThanOrEqual(13 - 0.01);
});

test("S52 the toolbar is one line and the diagram fills the panel below it @interaction-toolbar", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "design", media: "dynamic", window: "7d" });
  await expect(diagram(page).locator("svg")).toBeVisible({ timeout: 15_000 });
  await page.locator('[data-testid="interaction-add-lane"]').selectOption({ index: 1 });
  await expect(page.locator('[data-testid="interaction-lanes"] li')).toHaveCount(1);
  const ids = ["interaction-scenario", "interaction-lanes", "interaction-add-lane", "interaction-hops", "interaction-link-rule", "interaction-fit", "interaction-zoom-out", "interaction-zoom-in"];
  const boxes = [];
  for (const id of ids) {
    await expect(page.locator(`[data-testid="${id}"]`)).toBeVisible({ timeout: 15_000 });
    boxes.push((await page.locator(`[data-testid="${id}"]`).boundingBox())!);
  }
  // One line, in order: every item shares a row with the first and sits to the right of the one before.
  for (let i = 1; i < boxes.length; i++) {
    expect(boxes[i].y).toBeLessThan(boxes[0].y + boxes[0].height);
    expect(boxes[i].y + boxes[i].height).toBeGreaterThan(boxes[0].y);
    expect(boxes[i].x).toBeGreaterThanOrEqual(boxes[i - 1].x + boxes[i - 1].width - 1);
  }
  await expect(page.locator('[data-testid="interaction-description"]')).toHaveCount(0);
  await expect(page.locator('[data-testid="interaction-rel-types"]')).toHaveCount(0);
  const panel = (await page.locator('[data-testid="interaction-view"]').boundingBox())!;
  const toolbar = (await page.locator(".interaction-controls").boundingBox())!;
  const vp = (await page.locator('[data-testid="interaction-viewport"]').boundingBox())!;
  expect(Math.abs(vp.width - panel.width)).toBeLessThanOrEqual(2);
  expect(Math.abs(vp.x - panel.x)).toBeLessThanOrEqual(2);
  expect(Math.abs(vp.y - (toolbar.y + toolbar.height))).toBeLessThanOrEqual(2);
  expect(Math.abs(vp.y + vp.height - (panel.y + panel.height))).toBeLessThanOrEqual(2);
});

// Message labels top to bottom, as [number, step id].
const messageOrder = async (page: Page) =>
  (
    await diagram(page).evaluate((n) =>
      [...n.querySelectorAll("svg .messageText, svg .noteText")]
        .map((t) => ({ y: t.getBoundingClientRect().y, text: t.textContent ?? "" }))
        .sort((a, b) => a.y - b.y)
        .map((m) => m.text),
    )
  ).map((t) => /^\s*(\d+)\.\s+([A-Z]+-\d+)/.exec(t)?.slice(1) ?? []);

test("S52 messages are numbered in next_step order, hover shows the step, click opens it, headers stay @interaction-messages", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "design", media: "dynamic", window: "7d" });
  await expect(diagram(page)).toContainText("STP-4", { timeout: 15_000 });
  // DSC-029 has STP-4 → STP-5 by next_step.
  expect(await messageOrder(page)).toEqual([["1", "STP-4"], ["2", "STP-5"]]);

  const svg = diagram(page).locator("svg");
  const headers = svg.locator("rect.actor-top");
  const headerCount = await headers.count();
  expect(headerCount).toBeGreaterThanOrEqual(2);
  await expect(svg.locator(".actor-bottom")).toHaveCount(0);
  await expect(svg.locator("rect.actor")).toHaveCount(headerCount);

  const message = diagram(page).locator("svg .messageText, svg .noteText").first();
  await message.hover();
  const tip = page.locator('[data-testid="interaction-tooltip"]');
  await expect(tip).toContainText("Request refund");
  await expect(tip).toContainText("STP-4");

  // Zoom in, then drag the diagram up past the lane headers: they stay at the viewport's top.
  const vp = page.locator('[data-testid="interaction-viewport"]');
  for (let i = 0; i < 3; i++) await page.locator('[data-testid="interaction-zoom-in"]').click();
  const box = (await vp.boundingBox())!;
  const vh = page.viewportSize()!.height;
  const y0 = Math.min(box.y + box.height, vh) - 10;
  await page.mouse.move(box.x + 10, y0);
  await page.mouse.down();
  await page.mouse.move(box.x + 10, y0 - 200, { steps: 5 });
  await page.mouse.up();
  for (const h of await headers.all()) {
    const hb = (await h.boundingBox())!;
    expect(Math.abs(hb.y - box.y), "participant box stays at the top").toBeLessThanOrEqual(1);
    const labels = h.locator("..").locator("text.actor");
    expect(await labels.count()).toBeGreaterThan(0);
    for (const label of await labels.all()) {
      await expect(label).toBeVisible();
      const lb = (await label.boundingBox())!;
      expect(lb.y, "participant label stays inside its box").toBeGreaterThanOrEqual(hb.y - 1);
      expect(lb.y + lb.height).toBeLessThanOrEqual(hb.y + hb.height + 1);
    }
  }
  await expect(svg.locator(".actor-bottom")).toHaveCount(0);
  await expect(svg.locator("rect.actor")).toHaveCount(headerCount);

  await page.locator('[data-testid="interaction-fit"]').click();
  await message.click();
  await expect.poll(() => new URL(page.url()).searchParams.get("element"), { timeout: 15_000 }).toBe("STP-4");
});

test("S52 messages follow the next_step chain STP-1 then STP-2 @interaction-messages", async ({ page }) => {
  await openInteraction(page);
  await pickTwoLanesAndScenario(page);
  await expect(diagram(page)).toContainText("STP-2", { timeout: 15_000 });
  expect(await messageOrder(page)).toEqual([
    ["1", "STP-1"],
    ["2", "STP-2"],
  ]);
});

/**
 * @implements COM-1106 — the Interaction view of a branching and merging scenario
 * (DSC-038: STP-6 forks to STP-7/STP-8, which merge into STP-9) shows the sequence
 * diagram or the branch note, with no console error and no error toast.
 */
test("S52 a branching scenario that merges again shows the diagram or the branch note, no console error, no toast @interaction-branches @interaction-branch-merge", async ({ page }, info) => {
  const errors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") errors.push(msg.text());
  });
  page.on("pageerror", (err) => errors.push(err.message));
  await openElementViewByUrl(page, { elementId: "DSC-038", time: "design", media: "dynamic", window: "7d" });
  await page.locator('[data-testid="interaction-view"]').waitFor({ state: "visible", timeout: 15_000 });
  await expect.poll(() => new URL(page.url()).searchParams.get("element")).toBe("DSC-038");
  const drawn = diagram(page);
  const svg = drawn.locator("svg");
  await expect(svg).toBeVisible({ timeout: 15_000 });
  // Check the merge as well as both branches. Counting numbered messages
  // excludes the branch note, which also mentions the fork and its targets.
  const messages = svg.locator(".messageText, .noteText");
  for (const id of ["STP-6", "STP-7", "STP-8", "STP-9"]) {
    await expect(messages.filter({ hasText: new RegExp(`^\\s*\\d+\\.\\s+${id}\\b`) })).toHaveCount(1);
  }
  // Either the alt fragment (one section per branch) or the note listing the branches.
  const fragment = svg.locator(".labelText").filter({ hasText: /^alt$/ });
  const branchNote = svg.locator(".noteText").filter({ hasText: "STP-6 branches to" });
  await expect(fragment.or(branchNote).first()).toBeVisible();
  const branchLabels = svg.locator(".loopText, .noteText");
  await expect(branchLabels.filter({ hasText: /\byes\b/ })).toHaveCount(1);
  await expect(branchLabels.filter({ hasText: /\bno\b/ })).toHaveCount(1);
  await expect(page.locator('.error-state, [role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid*="toast"]')).toHaveCount(0);
  await info.attach("branching-merging-scenario", { body: await page.screenshot(), contentType: "image/png" });
  expect(errors, "console errors while drawing the branching and merging scenario").toEqual([]);
});
