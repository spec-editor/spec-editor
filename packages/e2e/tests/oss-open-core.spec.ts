import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, readPorts, type ViewMode } from "./helpers.js";
import { assertNoPaidElements } from "./oss-paid-elements.js";

/**
 * @oss-e2e — the open core under SPEC_EDITOR_PROFILE=oss with the plugin
 * directory absent (the stand starts both servers that way, see
 * `standPluginsPath`): open the model, browse aspects, an element and its
 * links, traceability, export. Every screen is attached as a screenshot and
 * none shows a paid screen, tab, button or command.
 *
 * @implements COM-609
 */
test.skip(process.env.SPEC_EDITOR_PROFILE !== "oss", "runs only under SPEC_EDITOR_PROFILE=oss");

const SCREENS: Array<{ name: string; view: ViewMode; element?: string }> = [
  { name: "open-model", view: "diagram" },
  { name: "element-and-links", view: "diagram", element: "MOD-1" },
  // The graph views (trace, overview) are Atlas plugin views; the core traceability screen is the report table.
  { name: "traceability", view: "report" },
];

test("@oss-e2e open-core scenarios show no paid element", async ({ page }, testInfo) => {
  const { mcpPort } = readPorts();
  for (const s of SCREENS) {
    await test.step(s.name, async () => {
      await openView(page, s.view, { element: s.element });
      await testInfo.attach(s.name, { body: await page.screenshot(), contentType: "image/png" });
      await assertNoPaidElements(page, mcpPort);
    });
  }
  await test.step("export", async () => {
    // The export entry is offered for scenarios and sections only (ElementDetail), so a scenario is opened.
    await openView(page, "diagram", { element: "DSC-029" });
    await page.getByTestId("element-card-overflow-btn").first().click();
    await expect(page.getByTestId("edit-detail-export-manual-btn")).toBeVisible();
    await testInfo.attach("export", { body: await page.screenshot(), contentType: "image/png" });
    await assertNoPaidElements(page, mcpPort);
  });
});

test("@oss-e2e a planted paid element fails the check and is named", async ({ page }) => {
  const { mcpPort } = readPorts();
  await openView(page, "diagram");
  await page.evaluate(() => {
    const b = document.createElement("button");
    b.textContent = "Delivery";
    b.style.cssText = "position:fixed;top:0;left:0;width:80px;height:24px";
    document.body.appendChild(b);
  });
  const err = await assertNoPaidElements(page, mcpPort).then(() => null, (e: Error) => e);
  expect(err, "the oss run must fail on a planted paid element").not.toBeNull();
  expect(err!.message).toContain('control "Delivery"');
});
