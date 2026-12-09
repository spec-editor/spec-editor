import { expect, type Locator } from "@playwright/test";
import { test } from "./atlas-frames.js";
import { mcpCallTool, openElementViewByUrl, readPorts } from "./helpers.js";

const MODULE = "MOD-9101";
const SUB_MODULE = "MOD-9102";
const LEAVES = ["COM-9101", "COM-9102"];
const SEEDED = [MODULE, SUB_MODULE, ...LEAVES];

/**
 * A module holding a sub-module and leaf components: the Modules aspect draws
 * every module (the sub-module included) with «subsystem» and every leaf with
 * «component"; zooming into the module and the sub-module keeps both keywords,
 * and neither the console nor an error toast reports a problem. The console
 * guard comes from atlas-frames (every console error fails the test).
 *
 * @implements REQ-340
 * @implements REQ-382
 * @implements REQ-383
 */
test("modules aspect draws modules as «subsystem» and leaves as «component» when zoomed @uml-subsystem", async ({ page }, testInfo) => {
  test.setTimeout(240_000);
  const { mcpPort } = readPorts();
  const write = async (args: Record<string, unknown>) => {
    const text = await mcpCallTool(mcpPort, "write_element", { intent: "create", derived_from: [], ...args });
    if (/"status":\s*"error"/.test(text)) throw new Error(`seed ${String(args.id)} refused: ${text}`);
  };
  try {
    await write({ id: MODULE, aspect: "modules", element_type: "module", title: "Subsystem e2e module" });
    await write({ id: SUB_MODULE, aspect: "modules", element_type: "module", title: "Subsystem e2e sub-module", parent: MODULE });
    await write({ id: LEAVES[0], aspect: "modules", element_type: "component", title: "Subsystem e2e leaf one", parent: MODULE });
    await write({ id: LEAVES[1], aspect: "modules", element_type: "component", title: "Subsystem e2e leaf two", parent: SUB_MODULE });

    await page.setViewportSize({ width: 1440, height: 900 });
    await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
    const canvas = page.getByTestId("canvas");
    await expect(canvas).toBeVisible({ timeout: 60_000 });
    await expect(canvas).toHaveAttribute("data-layout-state", "ready", { timeout: 60_000 });
    await expect(canvas).toHaveAttribute("data-camera-state", "ready", { timeout: 60_000 });

    const shot = async (name: string) => {
      await page.evaluate(() => document.fonts.ready);
      const path = testInfo.outputPath(`${name}.png`);
      await page.screenshot({ path });
      await testInfo.attach(name, { path, contentType: "image/png" });
    };
    const open = async (node: Locator, name: string | RegExp) => {
      if (await node.getAttribute("data-expanded") !== "true") {
        // A compact subsystem card (REQ-382) drops the "Open" link and keeps the nested-elements chip, which opens it.
        const link = node.getByRole("button", { name: typeof name === "string" ? `Open ${name}` : name, exact: typeof name === "string" });
        const chip = node.locator('[data-testid^="subsystem-children-"]');
        await (await link.count() ? link : chip).first().click();
      }
      await expect(node).toHaveAttribute("data-expanded", "true", { timeout: 30_000 });
      await expect(canvas).toHaveAttribute("data-camera-state", "ready", { timeout: 30_000 });
    };

    // Open the Modules aspect.
    const aspect = canvas.getByTestId("aspect-modules");
    await expect(aspect).toBeVisible({ timeout: 30_000 });
    await open(aspect, /^Open /);

    // Zoom into the module: its frame header carries «subsystem»; the nested
    // sub-module card is a subsystem, the leaf card a component.
    const module = canvas.getByTestId(`element-${MODULE}`);
    await expect(module).toBeVisible({ timeout: 30_000 });
    await open(module, MODULE);
    await expect(module.locator(".uml-stereotype").first()).toHaveText("«subsystem»");
    await expect(canvas.getByTestId(`element-${SUB_MODULE}`).locator(".uml-stereotype").first()).toHaveText("«subsystem»");
    await expect(canvas.getByTestId(`element-${LEAVES[0]}`).locator(".uml-stereotype").first()).toHaveText("«component»");
    await shot("uml-subsystem-module");

    // Zoom into the sub-module: same keywords one level down.
    const sub = canvas.getByTestId(`element-${SUB_MODULE}`);
    await open(sub, SUB_MODULE);
    await expect(sub.locator(".uml-stereotype").first()).toHaveText("«subsystem»");
    await expect(canvas.getByTestId(`element-${LEAVES[1]}`).locator(".uml-stereotype").first()).toHaveText("«component»");
    await shot("uml-subsystem-sub-module");

    await expect(page.locator('.atlas-update-error, .atlas-validation-errors, .toast-error, [data-testid="error-toast"]')).toHaveCount(0);
  } finally {
    // Children first; leave the shared worker fixture clean for later specs.
    for (const id of [...SEEDED].reverse()) {
      await mcpCallTool(mcpPort, "delete_element", { element_id: id, force: true }).catch(() => undefined);
    }
  }
});
