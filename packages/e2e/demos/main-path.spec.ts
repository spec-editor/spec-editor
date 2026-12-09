import { expect } from "@playwright/test";
import { test } from "../tests/console-guard.js";
import { mcpCallTool, openElementViewByUrl, readPorts } from "../tests/helpers.js";
import { prepareScreencastPage, recordScreencast, waitForStandWarmup, type Present } from "./demo-helpers.js";

/** @implements REQ-284 */
test.use({ colorScheme: "light", ownModel: true });

const TITLE = "Specs get lost between the model, the diagrams and the code: follow one requirement through them";

/**
 * Screencast 1, the main path, on spec-editor's own model: the Modules aspect
 * diagram zoomed into MOD-001 and its sub-module MOD-025, the user scenarios use-case diagram zoomed into
 * the sub-scenarios of HLS-005, then REQ-003 by search with its wording,
 * acceptance criteria and the Code panel of its @implements files, then the
 * Delivery Features list, a feature's Path tab and an owner priority raise.
 *
 * @implements REQ-284
 * @implements REQ-428
 */
test("demo: main path, from module zoom to REQ-003 and its code @release-demo-main-path", async ({ page }) => {
  test.setTimeout(540_000);
  await mcpCallTool(readPorts().mcpPort, "list_all_elements", {});
  await waitForStandWarmup(readPorts().mcpPort);
  const canvas = page.getByTestId("canvas");
  const ready = async () => {
    await expect(canvas).toHaveAttribute("data-layout-state", "ready", { timeout: 60_000 });
    await expect(canvas).toHaveAttribute("data-camera-state", "ready", { timeout: 60_000 });
  };
  const prepare = async () => {
    await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
    await prepareScreencastPage(page);
    await ready();
  };
  /**
   * Opens (zooms into) a node of the diagram through its own Open button; a
   * compact «subsystem» card (REQ-382) shows only its nested-elements chip.
   */
  const zoomInto = (id: string) => async () => {
    const node = canvas.getByTestId(`element-${id}`);
    if (await node.getAttribute("data-expanded") === "true") return;
    await node.getByRole("button", { name: `Open ${id}`, exact: true }).or(node.getByTestId(`subsystem-children-${id}`)).first().click();
  };
  const zoomed = (id: string) => async () => {
    await expect(canvas.getByTestId(`element-${id}`)).toHaveAttribute("data-expanded", "true", { timeout: 30_000 });
    await ready();
    await page.evaluate(() => document.fonts.ready.then(() => undefined));
  };

  const walk = async (present: Present) => {
    await present(TITLE, canvas);
    const modules = page.getByTestId("tree-aspect-modules");
    await present("Aspect diagram: open the Modules aspect", modules, () => modules.click(),
      () => expect(canvas.getByTestId("element-MOD-001")).toBeVisible({ timeout: 30_000 }));
    await present("Zoom into module MOD-001: its sub-modules", canvas.getByTestId("element-MOD-001"),
      zoomInto("MOD-001"), zoomed("MOD-001"));
    await present("Zoom into one sub-module until its components are readable", canvas.getByTestId("element-MOD-025"),
      zoomInto("MOD-025"), zoomed("MOD-025"));
    const scenarios = page.getByTestId("tree-aspect-user_scenarios");
    await present("User scenarios aspect: the use-case diagram", scenarios, () => scenarios.click(),
      () => expect(canvas.getByTestId("element-HLS-005")).toBeVisible({ timeout: 30_000 }));
    await present("Zoom into the sub-scenarios of one high-level scenario", canvas.getByTestId("element-HLS-005"),
      zoomInto("HLS-005"), zoomed("HLS-005"));
    const search = page.locator(".tree-search input");
    await present("Find a requirement by search: REQ-003", search, () => search.fill("REQ-003"),
      () => expect(page.locator('.element-item[data-element-id="REQ-003"]').first()).toBeVisible({ timeout: 30_000 }));
    const item = page.locator('.element-item[data-element-id="REQ-003"]').first();
    await present("Open REQ-003", item, () => item.click(),
      () => expect(page.getByRole("complementary", { name: "Selection inspector" }).locator(".selected-id")).toHaveText("REQ-003", { timeout: 30_000 }));
    const text = page.getByTestId("axis-media-text");
    await present("Design × Text: the requirement as written", text, () => text.click(),
      () => expect(page.getByTestId("element-design-text")).toBeVisible({ timeout: 30_000 }));
    await present("Its wording", page.getByTestId("design-text"));
    await present("Its acceptance criteria", page.getByTestId("design-acceptance"));
    const code = page.getByTestId("design-code");
    await expect(code.getByTestId("code-row").first()).toBeVisible({ timeout: 30_000 });
    await present("Code panel: the files that @implements REQ-003", code);

    // Delivery segment (REQ-428): Features list, Path tab, owner priority, Board card.
    // Design × Dynamic first opens its Interaction view, which reads the full
    // element list again after `prepare` reloaded the page; going on to the
    // Delivery tab in the same step keeps that spinner off the film (REQ-284).
    const dynamic = page.getByTestId("axis-media-dynamic");
    const delivery = page.getByTestId("axis-view-delivery");
    await present("Delivery: what is being built now", dynamic, async () => { await dynamic.click(); await delivery.click(); },
      () => expect(page.getByTestId("delivery-tab-features")).toBeVisible({ timeout: 30_000 }));
    const featuresTab = page.getByTestId("delivery-tab-features");
    await present("Features: one row per open feature", featuresTab, () => featuresTab.click(),
      () => expect(page.getByTestId("features-row").first()).toBeVisible({ timeout: 30_000 }));
    const rows = page.getByTestId("features-row");
    await present("Its stage, progress and what it waits for", rows.first());
    await present("Click a row to see its elements", rows.first(), () => rows.first().click(),
      () => expect(page.getByTestId("features-element").first()).toBeVisible({ timeout: 30_000 }));
    await present("Filters: open or done, features or bugs, search", page.getByTestId("features-show"));
    // The Backlog lists the unapproved sources the board reports; it may be empty on the stand.
    const backlog = page.getByTestId("features-backlog");
    await present("Backlog: not started yet, each with a Start action", backlog.locator("summary"),
      () => backlog.locator("summary").click(),
      () => expect(backlog).toHaveAttribute("open", "", { timeout: 30_000 }));
    const start = backlog.getByTestId("features-start").first();
    if (await start.isVisible()) await present("Start approves the source and moves it into the table", start);
    const title = rows.first().getByTestId("features-title");
    await present("Select a feature to see its path", title, () => title.click(),
      () => expect(page.getByTestId("inspector-tab-path")).toBeVisible({ timeout: 30_000 }));
    const pathTab = page.getByTestId("inspector-tab-path");
    await present("Path tab", pathTab, () => pathTab.click(),
      () => expect(page.getByTestId("path-tab")).toBeVisible({ timeout: 30_000 }));
    const current = page.getByTestId("path-step").and(page.locator(':not([data-state="done"]):not([data-state="not_started"])')).first();
    await present("The steps from now to Done; the current step is marked", current);
    const second = page.locator('[data-testid="features-row"]').nth(1);
    await present("Raise priority from the row menu", second.getByTestId("features-menu").locator("summary"),
      () => second.getByTestId("features-menu").locator("summary").click(),
      () => expect(second.getByTestId("features-menu-raise")).toBeVisible({ timeout: 30_000 }));
    const raise = second.getByTestId("features-menu-raise");
    await present("Raise one step", raise, () => raise.click(),
      () => expect(page.getByTestId("features-priority-notice")).toBeVisible({ timeout: 120_000 }));
    await present("The notice keeps an Undo", page.getByTestId("features-priority-notice"));
    const board = page.getByTestId("delivery-tab-board");
    await present("Board: the card shows the new priority", board, () => board.click(), async () => {
      await expect(page.getByTestId("delivery-row").first()).toBeVisible({ timeout: 30_000 });
      await expect(page.getByTestId("delivery-row").nth(1)).toBeVisible({ timeout: 30_000 });
    });
    const topCardLink = page.getByTestId("delivery-row").first().getByTestId("element-link");
    await topCardLink.click();
    const detailsTab = page.getByTestId("inspector-tab-details");
    if (await detailsTab.isVisible()) await detailsTab.click();
    const priorityPanel = page.getByTestId("card-priority-panel");
    await expect(priorityPanel).toBeVisible({ timeout: 30_000 });
    await present("Card priority: rank and queue", priorityPanel);
  };
  await recordScreencast(page, "main-path", TITLE, prepare, walk);
});
