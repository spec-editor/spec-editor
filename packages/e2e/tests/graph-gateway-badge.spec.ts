import { expect, type Locator, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, readPorts } from "./helpers.js";

/**
 * Gateway and merge badges (COM-1106 badge_step) on the Editor's graph canvas,
 * for the branching and merging scenario DSC-038 of the fixture: STP-6 forks
 * to STP-7 ("yes") and STP-8 ("no"), which merge into STP-9.
 *
 * The Editor's own tab on design × image is replaced by the atlas (COM-1530),
 * so the test mounts the Editor's canvas pipeline through the plugin API:
 * `shell.ui.graph.applyProfile` with the methodology's scenario profile
 * (`nodes: [step]`, `flow: next_step`) scoped to DSC-038, drawn by
 * `shell.ui.GraphCanvas`.
 *
 * @implements COM-1106
 */
type ShellGlobal = {
  React: { createElement(type: unknown, props: Record<string, unknown> | null, ...children: unknown[]): unknown };
  api: { registerView(args: { sectionId: string; view: Record<string, unknown> }): void };
  ui: {
    GraphCanvas: unknown;
    graph: {
      applyProfile(profile: Record<string, unknown>, elements: unknown[], scopeId?: string | null): unknown;
      defaultLayout: { layout(model: unknown, opts?: Record<string, unknown>): Promise<Map<string, { x: number; y: number }>> };
    };
  };
};

const STEPS = ["STP-6", "STP-7", "STP-8", "STP-9"];
const GATEWAY = '[data-testid="graph-gateway-badge"]';
const MERGE = '[data-testid="graph-merge-badge"]';

const canvas = (page: Page) => page.getByTestId("graph-badges-canvas");

function stepNode(page: Page, id: string): Locator {
  return canvas(page)
    .locator(".react-flow__node")
    .filter({ has: page.locator(".graph-node-card__id", { hasText: new RegExp(`^${id}$`) }) });
}

test("COM-1106 gateway badge on a branching step, merge badge on a merging step, none on a plain step @graph-gateway-badge", async ({ page }, info) => {
  const { mcpPort } = readPorts();
  const elements = await Promise.all(
    STEPS.map(async (id) => JSON.parse(await mcpCallTool(mcpPort, "read_element", { element_id: id })) as unknown),
  );

  await openElementViewByUrl(page, { time: "design", media: "text", view: "report", viewTestId: "view-text-report" });
  await page.evaluate(async (els) => {
    const shell = (window as unknown as { __specEditor: ShellGlobal }).__specEditor;
    const profile = { id: "user_scenarios", aspect: "user_scenarios", nodes: ["step"], edges: [], layout: "flow", flow: "next_step" };
    const model = shell.ui.graph.applyProfile(profile, els, "DSC-038");
    const positions = await shell.ui.graph.defaultLayout.layout(model, { direction: "LR" });
    const { createElement } = shell.React;
    const EditorCanvas = () =>
      createElement(
        "div",
        { "data-testid": "graph-badges-canvas", style: { width: "100%", height: 480 } },
        createElement(shell.ui.GraphCanvas, { model, positions }),
      );
    shell.api.registerView({
      sectionId: "spec",
      view: { id: "graph-badges", label: "Graph badges", tip: "Graph badges", component: EditorCanvas, timeAxis: "run", mediaAxis: "image" },
    });
  }, elements);

  // Design × Graph already holds the three views the menu shows (COM-2229), so the badge canvas lives in Run × Graph.
  await page.getByTestId("axis-time-run").click();
  await page.getByRole("tablist", { name: "Media axis" }).getByRole("tab", { name: "Graph" }).click();
  await page.getByRole("tablist", { name: "View" }).getByRole("tab", { name: "Graph badges" }).click();
  for (const id of STEPS) await expect(stepNode(page, id)).toHaveCount(1, { timeout: 15_000 });

  // A step with two outgoing next_step is a gateway, one with two incoming a merge.
  await expect(stepNode(page, "STP-6").locator(GATEWAY)).toHaveCount(1);
  await expect(stepNode(page, "STP-6").locator(MERGE)).toHaveCount(0);
  await expect(stepNode(page, "STP-9").locator(MERGE)).toHaveCount(1);
  await expect(stepNode(page, "STP-9").locator(GATEWAY)).toHaveCount(0);
  // A plain step (one in, one out) shows neither badge.
  for (const id of ["STP-7", "STP-8"]) {
    await expect(stepNode(page, id).locator(`${GATEWAY}, ${MERGE}`)).toHaveCount(0);
  }
  await expect(canvas(page).locator(GATEWAY)).toHaveCount(1);
  await expect(canvas(page).locator(MERGE)).toHaveCount(1);
  await info.attach("gateway-and-merge-badges", { body: await canvas(page).screenshot(), contentType: "image/png" });
});
