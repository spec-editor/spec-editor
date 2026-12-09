import { expect, type Locator } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, readPorts } from "./helpers.js";

/** @implements REQ-194 @implements REQ-195 */
async function expectReachable(controls: Locator) {
  expect(await controls.count()).toBeGreaterThan(0);
  const blocked = await controls.evaluateAll((nodes) => nodes.flatMap((node) => {
    const box = node.getBoundingClientRect();
    if (!box.width || !box.height) return [];
    const hit = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
    return hit && node.contains(hit) ? [] : [node.textContent?.trim() || node.getAttribute("aria-label")];
  }));
  expect(blocked, "controls must be reachable at their centres").toEqual([]);
}

async function expectWholeLabels(labels: Locator) {
  const broken = await labels.evaluateAll((nodes) => nodes.flatMap((node) => {
    const range = document.createRange();
    const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    const box = node.getBoundingClientRect();
    const problems: string[] = [];
    let text;
    while ((text = walker.nextNode())) {
      for (const word of (text.textContent ?? "").matchAll(/\S+/g)) {
        range.setStart(text, word.index!);
        range.setEnd(text, word.index! + word[0].length);
        const rects = Array.from(range.getClientRects());
        if (new Set(rects.map((rect) => Math.round(rect.top))).size > 1 ||
            rects.some((rect) => rect.left < box.left || rect.right > box.right || rect.bottom > box.bottom)) {
          problems.push(word[0]);
        }
      }
    }
    return problems;
  }));
  expect(broken, "each word must fit inside its tab").toEqual([]);
}

async function expectPinnedFooter(dialog: Locator, bodySelector = ".edit-form-fields", actionsSelector = ".edit-form-actions") {
  const scroller = dialog.locator(bodySelector);
  const actions = dialog.locator(actionsSelector);
  await expect(actions).toBeVisible();
  await expectReachable(actions.locator("button"));
  // Stress overflow using an existing field, including short confirmation forms.
  await scroller.locator(":scope > *").first().evaluate((el) => { (el as HTMLElement).style.minHeight = "1200px"; });
  await scroller.evaluate((el) => { el.scrollTop = 0; });
  await expectReachable(actions.locator("button"));
  const before = (await actions.boundingBox())!;
  const dialogBox = (await dialog.boundingBox())!;
  expect(before.y).toBeGreaterThan(dialogBox.y);
  expect(before.y + before.height).toBeLessThanOrEqual(dialogBox.y + dialogBox.height);
  const overflow = await scroller.evaluate((el) => {
    const overflow = el.scrollHeight > el.clientHeight;
    el.scrollTop = el.scrollHeight;
    return overflow;
  });
  expect(overflow, "form body must scroll independently").toBe(true);
  await expectReachable(actions.locator("button"));
  const after = (await actions.boundingBox())!;
  expect(Math.abs(before.y - after.y), "footer must stay fixed while the body scrolls").toBeLessThan(1);
}

for (const theme of ["light", "dark"] as const) {
  for (const width of [1100, 1440]) {
    test(`labels, adjacent cells and dialog footers at ${width} ${theme} @labels-dialog-footers`, async ({ page }, testInfo) => {
      test.setTimeout(120_000);
      await page.setViewportSize({ width, height: 720 });
      await page.addInitScript((theme) => {
        localStorage.setItem("theme", theme);
        localStorage.setItem("specEditor.panelLeftWidth", "180");
      }, theme);
      await openView(page, "diagram");
      const { baseUrl } = readPorts();
      for (const time of ["design", "run"]) {
        for (const media of ["text", "image", "dynamic"]) {
          await page.goto(`${baseUrl}?time=${time}&media=${media}`);
          await page.waitForFunction(() => (window as unknown as { __specEditor?: { plugins?: { status?: string } } }).__specEditor?.plugins?.status === "ready");
          const matrix = page.locator(".axis-switcher");
          await expect(matrix).toBeVisible();
          await expectWholeLabels(matrix.locator('[role="tab"]'));
          await expectReachable(matrix.locator('[role="tab"]'));
          await page.screenshot({ path: testInfo.outputPath(`rail-${time}-${media}.png`) });
        }
      }

      await page.goto(`${baseUrl}?time=design&media=text&view=report`);
      const report = page.getByTestId("trace-report");
      await expect(report).toBeVisible();
      const status = report.locator('[data-sort-key="status"]');
      const delivery = report.locator('[data-sort-key="delivery"]');
      const statusBox = (await status.boundingBox())!;
      const deliveryBox = (await delivery.boundingBox())!;
      expect(deliveryBox.x - statusBox.x - statusBox.width, "Status and Delivery headings need a visible gutter").toBeGreaterThanOrEqual(12);
      await expectWholeLabels(report.locator("th button"));
      for (const heading of await report.locator("th button").all()) {
        await heading.scrollIntoViewIfNeeded();
        await expectReachable(heading);
      }
      await report.evaluate((el) => { el.scrollLeft = 0; });
      const rows = report.getByTestId("trace-report-row");
      expect(await rows.count()).toBeGreaterThan(0);
      for (const row of await rows.all()) {
        const gap = await row.evaluate((el) => {
          const range = document.createRange();
          range.selectNodeContents(el.children[1]);
          const status = range.getBoundingClientRect();
          range.selectNodeContents(el.children[2]);
          return range.getBoundingClientRect().left - status.right;
        });
        expect(gap, "Status and Delivery values need a visible gutter").toBeGreaterThanOrEqual(12);
      }
      await page.screenshot({ path: testInfo.outputPath("report.png") });

      await page.getByRole("button", { name: "＋ New element", exact: true }).click();
      const create = page.getByRole("dialog", { name: "New element", exact: true });
      await expect(create.getByTestId("edit-form-submit")).toBeEnabled();
      await expectPinnedFooter(create);
      await page.screenshot({ path: testInfo.outputPath("new-element.png") });
      await create.getByTestId("edit-form-cancel").click();
      await expect(create).toHaveCount(0);

      const reportBug = page.getByTestId("report-bug-button");
      if (await reportBug.count()) {
        await reportBug.click();
        const dialog = page.getByRole("dialog", { name: "Report bug", exact: true });
        await expectPinnedFooter(dialog);
        await page.screenshot({ path: testInfo.outputPath("report-bug.png") });
        await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
        await expect(dialog).toHaveCount(0);
      }

      const reengineer = page.getByTestId("reengineer-shortcut");
      if (await reengineer.count()) {
        await reengineer.click();
        const dialog = page.getByRole("dialog").filter({ has: page.getByTestId("run-agent-form") });
        await expectPinnedFooter(dialog);
        await dialog.getByTestId("run-agent-cancel").click();
        await expect(dialog).toHaveCount(0);
      }

      await page.goto(`${baseUrl}?element=DSC-029&time=design&media=text`);
      await page.getByTestId("element-card-overflow-btn").first().click();
      await page.getByTestId("edit-detail-export-manual-btn").click();
      const exportDialog = page.getByTestId("manual-export-dialog");
      await expectPinnedFooter(exportDialog, ".edit-confirm-message", ".edit-confirm-actions");
      await exportDialog.getByRole("button", { name: "Cancel", exact: true }).click();
      await expect(exportDialog).toHaveCount(0);
    });
  }
}
