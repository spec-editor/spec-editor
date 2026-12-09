import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/**
 * S70 — sections of the design × text element card: the fixed order
 * Description, Attributes, Acceptance, Delivery, Relationships, Provenance;
 * a collapsed section stays collapsed for another element of the same type;
 * no plugin block follows the last section.
 *
 * @implements CON-093
 */
const ORDER = ["description", "attributes", "acceptance", "delivery", "relationships", "provenance"];

const card = (elementType: string) => ({
  title: "Sections fixture",
  status: "reviewed",
  element_type: elementType,
  content: "Fixture element with every section filled.",
  attributes: { interface: "run()" },
  acceptance: [{ id: "AC-1", kind: "judge", expected: "The card keeps its order" }],
  derived_from: ["SRC-1"],
  titles: { "SRC-1": "Owner review" },
  relationships: { implements: [{ target: "REQ-1" }] },
  own: { plan: { plan_id: "PLAN-MOD-1-0a1b2c3d", status: "in_progress" }, tasks: [], verify: [], deploy: null },
});

async function mockCard(page: Page, type: () => string) {
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "load_card") return route.continue();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify(card(type())) }] },
      }),
    });
  });
}

const openCard = (page: Page, elementId: string) =>
  openElementViewByUrl(page, { elementId, time: "design", media: "text", viewTestId: "element-design-text" });

test("S70 element card sections keep their order and collapsed state @element-card-sections-order", async ({ page }) => {
  let type = "module";
  await mockCard(page, () => type);
  await openCard(page, "MOD-1");

  const body = page.locator('[data-testid="element-design-text"] .element-design-text-body');
  const sections = body.locator("[data-card-section]");
  await expect(sections).toHaveCount(ORDER.length);
  expect(await sections.evaluateAll((els) => els.map((e) => e.getAttribute("data-card-section")))).toEqual(ORDER);
  // No block of any kind, plugin or not, follows the last section.
  expect(await body.evaluate((el) => el.lastElementChild?.getAttribute("data-card-section"))).toBe("provenance");
  await step(page, null, "element-card-sections-order");

  const attributes = body.locator('[data-card-section="attributes"]');
  await expect(attributes.getByTestId("design-attributes-table")).toBeVisible();
  await attributes.getByTestId("design-section-toggle").click();
  await expect(attributes).toHaveAttribute("data-collapsed", "true");
  await expect(attributes.getByTestId("design-attributes-table")).toHaveCount(0);

  // Another element of the same type opens with the section still collapsed.
  await openCard(page, "IMP-1");
  await expect(attributes).toHaveAttribute("data-collapsed", "true");
  await expect(attributes.getByTestId("design-attributes-table")).toHaveCount(0);
  await expect(body.locator('[data-card-section="acceptance"]').getByTestId("design-ac-row")).toHaveCount(1);
  await step(page, null, "element-card-sections-collapsed");

  // The state is per element type: another type opens expanded.
  type = "component";
  await openCard(page, "DSC-029");
  await expect(attributes).toHaveAttribute("data-collapsed", "false");
  await expect(attributes.getByTestId("design-attributes-table")).toBeVisible();
});
