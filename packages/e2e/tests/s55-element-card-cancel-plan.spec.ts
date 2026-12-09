import { expect, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { deleteElementCard, openElementViewByUrl, readPorts, seedElementCard, step, uiLabel } from "./helpers.js";

/**
 * S55 — the design × text element card offers «Cancel plan» next to the
 * element's plan; clicking it asks the one question (must the code already
 * implemented under the plan be actively removed? yes / no). The card with
 * the question open is compared with a reference screenshot (the vision
 * check's reference, `s55-element-card-cancel-plan.spec.ts-snapshots/`).
 *
 * @implements CON-035
 * @implements WID-079
 */
const CARD = {
  aspect: "modules",
  element_type: "component",
  title: "Cancel plan fixture",
  status: "reviewed",
  content: "Fixture element with a plan.",
  attributes: {},
  acceptance: [],
  relationships: {},
  own: { plan: { plan_id: "PLAN-1", status: "active" }, tasks: [{ task_id: "TASK-1", status: "done" }] },
};

test("S55 element card cancel plan @element-card-cancel-plan", async ({ page }) => {
  const { mcpPort } = readPorts();
  try {
    await seedElementCard(mcpPort);
    const cancelCalls: unknown[] = [];
    await page.route("**/mcp", async (route: Route) => {
      let body: { id?: number; params?: { name?: string; arguments?: { element_id?: string; plan_id?: string } } } | undefined;
      try {
        body = route.request().postDataJSON();
      } catch {
        body = undefined;
      }
      const name = body?.params?.name;
      const answer = name === "load_card" && body?.params?.arguments?.element_id === "COM-1000"
        ? CARD : name === "cancel_plan" && body?.params?.arguments?.plan_id === "PLAN-1" ? { ok: true } : undefined;
      if (!answer) return route.continue();
      if (name === "cancel_plan") cancelCalls.push(body?.params?.arguments);
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          jsonrpc: "2.0",
          id: body!.id,
          result: { content: [{ type: "text", text: JSON.stringify(answer) }] },
        }),
      });
    });

    await openElementViewByUrl(page, {
      elementId: "COM-1000",
      time: "design",
      media: "text",
      viewTestId: "element-design-text",
    });

    // The action is in the header; the plan belongs to the Delivery section.
    const card = page.getByTestId("element-design-text");
    const delivery = card.getByTestId("design-delivery");
    const toggle = delivery.getByTestId("design-section-toggle");
    if (await toggle.getAttribute("aria-expanded") === "false") await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
    const plan = delivery.getByTestId("design-plan");
    await expect(plan.getByTestId("design-plan-chip")).toHaveText("PLAN-1");
    const cancel = card.getByTestId("cancel-plan");
    const button = cancel.getByTestId("cancel-plan-button");
    await expect(button).toHaveText(uiLabel("cardCancelPlan"));
    await button.click();
    const question = cancel.getByTestId("cancel-plan-question");
    await expect(question).toContainText(uiLabel("cardCancelPlanQuestion"));
    await expect(cancel.getByTestId("cancel-plan-yes")).toHaveText(uiLabel("cardCancelPlanYes"));
    await expect(cancel.getByTestId("cancel-plan-no")).toHaveText(uiLabel("cardCancelPlanNo"));

    await step(page, null, "element-card-cancel-plan", { description: "Cancel plan question open" });
    // Follows CON-035: the reference is the question block at the card's current
    // width (443 px; the earlier 444 px reference differed by sub-pixel rounding only).
    await expect(cancel).toHaveScreenshot("element-card-cancel-plan.png", { maxDiffPixelRatio: 0.05 });

    await cancel.getByTestId("cancel-plan-no").click();
    await expect(question).toHaveCount(0);
    await expect.poll(() => cancelCalls.length).toBe(1);
    expect(cancelCalls[0]).toMatchObject({ plan_id: "PLAN-1", remove_code: false });
  } finally {
    await deleteElementCard(mcpPort);
  }
});
