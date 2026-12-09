import { expect, type Page } from "@playwright/test";
import { fileURLToPath } from "node:url";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, readPorts } from "./helpers.js";

/**
 * REQ-338: the graph diagram groups elements by parent into packages and labels
 * each node with its ID, title and child count; a large aspect shows its top
 * level with a "shown N of M" note; drilling into a node (`node_path`, the
 * request MermaidDiagram sends on double-click) and back behaves as before.
 * The Mermaid text comes from the worker stand's real `generate_diagram` and is
 * drawn in the app page by the frontend's own Mermaid build.
 *
 * @implements REQ-338
 */
const MERMAID = fileURLToPath(new URL("../../frontend/node_modules/mermaid/dist/mermaid.min.js", import.meta.url));
const SEED_PREFIX = "UML-DRILL";
const SEED_COUNT = 61; // > GRAPH_TOP_LEVEL_CAP (60): the modules aspect is "large"

async function diagram(mcpPort: number, nodePath = ""): Promise<string> {
  const text = await mcpCallTool(mcpPort, "generate_diagram", {
    aspect: "modules", diagram_type: "graph", ...(nodePath ? { node_path: nodePath } : {}),
  });
  const parsed = JSON.parse(text) as { diagram?: string; error?: string };
  expect(parsed.error, "generate_diagram succeeds").toBeUndefined();
  return parsed.diagram ?? "";
}

/** Draws `code` into the page's diagram host, replacing the previous drawing. */
async function draw(page: Page, code: string, renderId: string) {
  await page.evaluate(async ({ code, renderId }) => {
    const mermaid = (window as unknown as { mermaid: any }).mermaid;
    mermaid.initialize({ startOnLoad: false, theme: "base", securityLevel: "strict" });
    let host = document.getElementById("uml-drilldown-host");
    if (!host) {
      host = document.createElement("div");
      host.id = "uml-drilldown-host";
      host.setAttribute("data-testid", "uml-drilldown");
      host.style.cssText = "position:fixed;inset:0;overflow:auto;z-index:10000;background:var(--bg);";
      document.body.appendChild(host);
    }
    const { svg } = await mermaid.render(renderId, code);
    host.innerHTML = svg;
  }, { code, renderId });
  const svg = page.getByTestId("uml-drilldown").locator("svg");
  await expect(svg).toBeVisible();
  return svg;
}

test("module diagram groups by parent with ID, title and child count, notes shown N of M, drills in and back @uml-drilldown", async ({ page }, testInfo) => {
  test.setTimeout(120_000);
  const { mcpPort } = readPorts();
  const errors: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(e.message));

  const ids = Array.from({ length: SEED_COUNT }, (_, i) => `${SEED_PREFIX}-${i}`);
  const seeded = JSON.parse(await mcpCallTool(mcpPort, "write_elements", {
    elements: ids.map((id) => ({
      intent: "create", id, aspect: "modules", element_type: "module",
      title: `Drill member ${id}`, derived_from: [], parent: "MOD-1",
    })),
  })) as { status?: string };
  expect(seeded.status, "seed batch accepted").toBe("ok");

  try {
    await page.setViewportSize({ width: 1440, height: 900 });
    await openElementViewByUrl(page, { time: "design", media: "text" });
    await page.addScriptTag({ path: MERMAID });

    // ── Top level of the large modules aspect ──
    const top = await diagram(mcpPort);
    let svg = await draw(page, top, "uml-top");
    const note = await svg.getByText(/shown \d+ of \d+/).first().innerText();
    const [, shown, total] = note.match(/shown (\d+) of (\d+)/)!.map(Number);
    expect(total, "M counts the seeded members").toBeGreaterThan(SEED_COUNT);
    expect(shown, "only the top level is shown").toBeLessThan(total);
    const mod1 = svg.locator('g.node[id*="flowchart-MOD_1-"]');
    await expect(mod1).toHaveCount(1);
    await expect(mod1).toContainText("MOD-1");
    await expect(mod1).toContainText("Checkout");
    await expect(mod1).toContainText(new RegExp(`\\((\\d+)\\)`));
    const count = Number(((await mod1.textContent()) ?? "").match(/\((\d+)\)/)![1]);
    expect(count, "MOD-1 child count includes the seeded members").toBeGreaterThanOrEqual(SEED_COUNT);
    await expect(svg.locator(`g.node[id*="flowchart-${SEED_PREFIX.replace("-", "_")}_0-"]`), "children stay hidden at top level").toHaveCount(0);
    const topShot = testInfo.outputPath("uml-drilldown-top.png");
    await page.screenshot({ path: topShot });
    await testInfo.attach("uml-drilldown-top", { path: topShot, contentType: "image/png" });

    // ── Drill into MOD-1: its members in the MOD-1 package ──
    const inner = await diagram(mcpPort, "MOD-1");
    svg = await draw(page, inner, "uml-drill");
    const pkg = svg.locator('g.cluster[id*="pkg_MOD_1"]');
    await expect(pkg).toHaveCount(1);
    await expect(pkg).toContainText(/MOD-1 Checkout module \(\d+\)/);
    const member = svg.locator(`g.node[id*="flowchart-${SEED_PREFIX.replace("-", "_")}_0-"]`);
    await expect(member).toHaveCount(1);
    await expect(member).toContainText(`${SEED_PREFIX}-0`);
    await expect(member).toContainText(`Drill member ${SEED_PREFIX}-0`);
    // The member box sits inside the package box.
    const [outer, box] = await Promise.all([pkg.locator("rect").first().boundingBox(), member.boundingBox()]);
    expect(box!.x).toBeGreaterThanOrEqual(outer!.x);
    expect(box!.y).toBeGreaterThanOrEqual(outer!.y);
    expect(box!.x + box!.width).toBeLessThanOrEqual(outer!.x + outer!.width);
    expect(box!.y + box!.height).toBeLessThanOrEqual(outer!.y + outer!.height);
    const drillShot = testInfo.outputPath("uml-drilldown-mod1.png");
    await page.screenshot({ path: drillShot });
    await testInfo.attach("uml-drilldown-mod1", { path: drillShot, contentType: "image/png" });

    // ── Back to the aspect: exactly the top level shown before ──
    const back = await diagram(mcpPort);
    expect(back, "drill-up returns the same top-level diagram").toBe(top);
    svg = await draw(page, back, "uml-back");
    await expect(svg.getByText(note)).toBeVisible();
    await expect(svg.locator('g.node[id*="flowchart-MOD_1-"]')).toHaveCount(1);

    await expect(page.getByRole("alert").filter({ hasText: /\S/ }), "no error toast").toHaveCount(0);
    expect(errors, "no console error").toEqual([]);
  } finally {
    for (const id of [...ids].reverse()) {
      await mcpCallTool(mcpPort, "delete_element", { element_id: id, force: true }).catch(() => {});
    }
  }
});
