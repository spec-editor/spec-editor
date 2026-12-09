import { expect, type Locator } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openView, readPorts, seedDeliveryBoard, selectFromElementTree } from "./helpers.js";

/** Each viewport owns a source in the worker's fixture and discards its edit.
 * @implements CON-021
 * @implements WID-115
 */
for (const height of [900, 600]) {
  test(`Delivery source editor scrolls to approval and Save at ${height}px @delivery-edit-scroll`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width: 1440, height });
    const { mcpPort } = readPorts();
    const sourceId = `SRC-BUG-840${height}`;
    try {
      const seeded = JSON.parse(await mcpCallTool(mcpPort, "write_element", {
        intent: "create", id: sourceId, aspect: "sources", element_type: "source",
        title: `Source editor scroll fixture at ${height}px`, status: "draft",
        content: "A fixture source for reaching owner approval and the editor footer by wheel.",
        attributes: { owner_approved: false }, derived_from: [],
      }));
      expect(seeded.status, "the scroll fixture source was created").toBe("ok");
      const before = JSON.parse(await mcpCallTool(
        mcpPort,
        "read_element", { element_id: sourceId },
      ));
      expect(before.attributes).toMatchObject({ owner_approved: false });
      await seedDeliveryBoard(page);
      await openView(page, "board");
      // Selecting from the tree opens the generic detail panel on Delivery.
      await selectFromElementTree(page, sourceId);
      const panel = page.locator(".panel-right");
      await expect(panel.getByTestId("design-header-id")).toHaveText(sourceId);
      await panel.getByTestId("element-card-overflow-btn").click();
      await panel.getByTestId("edit-detail-edit-btn").click();
      const form = panel.getByTestId("edit-form");
      const save = form.getByTestId("edit-form-submit");
      // Wait for the real stand's methodology before checking form scrolling.
      await expect(save).toBeEnabled({ timeout: 30_000 });
      await expect(save).not.toBeInViewport();
      await page.screenshot({ path: testInfo.outputPath("01-editor-top.png") });

      const card = panel.locator(".element-card");
      // Wheel over a form label, not the panel's resize handle, a textarea,
      // or a programmatic scrollIntoView:
      // the latter can move even overflow:hidden ancestors and hide this bug.
      await form.locator(".edit-form-label").first().hover();
      // Approval and Save need not fit one 600px screen: scroll by wheel until each one is reachable.
      const wheelUntilVisible = (target: Locator) => expect.poll(async () => {
        if (await target.evaluate((el) => {
          const r = el.getBoundingClientRect();
          const container = el.closest(".element-card")!.getBoundingClientRect();
          return r.top >= Math.max(0, container.top) && r.bottom <= Math.min(window.innerHeight, container.bottom);
        })) return true;
        await page.mouse.wheel(0, 200);
        return false;
      }, { intervals: [50] }).toBe(true);
      const approval = form.getByRole("checkbox", { name: "The owner ordered this work (set by human provenance at creation)", exact: true });
      await wheelUntilVisible(approval);
      expect(await card.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
      await expect(approval).toBeInViewport();
      await expect(approval).not.toBeChecked();
      await approval.check();
      await expect(approval).toBeChecked();
      await wheelUntilVisible(save);
      await save.click({ trial: true });
      await page.screenshot({ path: testInfo.outputPath("02-approval-and-save.png") });

      // Cancel discards the checkbox change; the fixture source stays unapproved.
      await form.getByRole("button", { name: "Cancel", exact: true }).click();
      await expect(form).toHaveCount(0);
      const after = JSON.parse(await mcpCallTool(
        mcpPort,
        "read_element", { element_id: sourceId },
      ));
      expect(after.attributes).toEqual(before.attributes);
      expect(after.content).toBe(before.content);
      expect(after.title).toBe(before.title);
    } finally {
      await mcpCallTool(mcpPort, "delete_element", { element_id: sourceId, force: true });
    }
  });
}
