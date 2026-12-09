import { expect, type Page, type TestInfo } from "@playwright/test";
import type { AtlasHostGlobals } from "../../frontend/src/shell/atlasHost.js";
import { test as guardedTest } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/** REQ-230 requires every console error to fail these scenarios, including
 * errors outside the plugin loader covered by the suite's console guard. */
export const test = guardedTest.extend<{ frameConsoleGuard: void; frameModelIds: string[] }>({
  frameConsoleGuard: [async ({ page }, use, testInfo) => {
    const errors: string[] = [];
    page.on("console", message => {
      if (message.type() === "error") errors.push(message.text());
    });
    page.on("pageerror", error => errors.push(error.message));
    await use();
    await testInfo.attach("atlas-console-errors", {
      body: JSON.stringify(errors, null, 2), contentType: "application/json",
    });
    expect(errors, "Atlas must produce no console or uncaught page errors").toEqual([]);
  }, { auto: true }],
  frameModelIds: async ({ page, frameConsoleGuard }, use) => {
    const ids: string[] = [];
    await use(ids);
    if (!ids.length) return;
    await page.getByTestId("atlas-edit-toggle").getByRole("switch").check();
    await page.evaluate(async ids => {
      const { atlas } = (window as unknown as { __specEditor: AtlasHostGlobals }).__specEditor;
      // Children go first; leave the shared worker fixture clean for later specs.
      for (const id of [...ids].reverse()) {
        await atlas.editing!.deleteElement({ id,
          expectedRevision: (await atlas.loadSnapshot()).snapshot.revision });
      }
    }, ids);
  },
});

/** Seed a real parent/child pair through the host port in the worker's fixture.
 * The otherwise empty requirements aspect keeps all three levels in view.
 * @implements REQ-230 */
export async function openAtlasFrames(page: Page, theme: "light" | "dark", modelIds: string[]) {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.addInitScript(t => window.localStorage.setItem("theme", t), theme);
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
  const edit = page.getByTestId("atlas-edit-toggle").getByRole("switch");
  await edit.check();
  const create = async (title: string, parent: string | null) => {
    const id = await page.evaluate(async ({ title, parent }) => {
      const { atlas } = (window as unknown as { __specEditor: AtlasHostGlobals }).__specEditor;
      const editing = atlas.editing!;
      const base = { aspect: "non_functional", elementType: "requirement", status: "confirmed", tags: [], attributes: {} };
      const id = await editing.allocateId(base);
      await editing.writeElement({ ...base, id, intent: "create", title, parent,
        expectedRevision: (await atlas.loadSnapshot()).snapshot.revision });
      return id;
    }, { title, parent });
    modelIds.push(id);
    return id;
  };
  const containerId = await create("Atlas frame test container", null);
  const leafId = await create("Atlas frame test leaf", containerId);
  await edit.uncheck();
  await page.reload();

  const canvas = page.getByTestId("canvas");
  await expect(canvas).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("view-atlas").locator('.se-atlas[data-chrome="host"]'))
    .toHaveAttribute("data-theme", theme);
  await expect(canvas).toHaveAttribute("data-layout-state", "ready");
  await expect(canvas).toHaveAttribute("data-camera-state", "ready");
  const aspect = canvas.getByTestId("aspect-non_functional");
  await aspect.getByRole("button", { name: /^Open / }).click();
  await expect(canvas).toHaveAttribute("data-camera-state", "ready");
  await expect(aspect).toHaveAttribute("data-expanded", "true");
  const container = canvas.getByTestId(`element-${containerId}`);
  const leaf = canvas.getByTestId(`element-${leafId}`);
  await expect(container).toHaveAttribute("data-expanded", "true");
  await expect(leaf).toBeVisible();
  await expect(leaf).toHaveAttribute("data-expanded", "false");
  for (const [node, depth] of [[aspect, "0"], [container, "1"], [leaf, "2"]] as const) {
    await expect(node).toHaveAttribute("data-depth", depth);
    await expect(node).toBeInViewport();
    await expect(node.locator(".uml-heading, .generic-heading")).toBeInViewport();
  }
  await page.evaluate(() => document.fonts.ready);
  return { canvas, aspect, container, leaf };
}

export type Rgba = [number, number, number, number];
interface ScreenRect {
  x: number;
  y: number;
  width: number;
  height: number;
}
export interface FrameSample {
  testid: string;
  depth: string | null;
  frame: string | null;
  background: Rgba;
  backgroundImage: string;
  headingBackground: Rgba | null;
  headingName: string | null;
  headingRect: ScreenRect | null;
  borders: { style: string; color: Rgba; screenPx: number }[];
  rect: ScreenRect;
}

/** Read rendered colours (including CSS color-mix) and border widths after both
 * glyph scaling and the React Flow camera transform, in screen CSS pixels. */
export async function sampleFrames(page: Page) {
  return page.getByTestId("canvas").evaluate(canvas => {
    const context = document.createElement("canvas").getContext("2d", { willReadFrequently: true })!;
    const rgba = (css: string): Rgba => {
      context.clearRect(0, 0, 1, 1);
      context.fillStyle = css;
      context.fillRect(0, 0, 1, 1);
      return Array.from(context.getImageData(0, 0, 1, 1).data) as Rgba;
    };
    const token = (name: string) => {
      const probe = document.createElement("span");
      probe.style.backgroundColor = `var(${name})`;
      canvas.append(probe);
      const color = rgba(getComputedStyle(probe).backgroundColor);
      probe.remove();
      return color;
    };
    const read = (shell: Element): FrameSample => {
      const glyph = shell.querySelector<HTMLElement>(".uml-glyph, .generic-glyph")!;
      const cs = getComputedStyle(glyph);
      const rect = glyph.getBoundingClientRect();
      const heading = glyph.querySelector<HTMLElement>(".uml-heading, .generic-heading");
      const headingRect = heading?.getBoundingClientRect();
      const scaleX = rect.width / parseFloat(cs.width);
      const scaleY = rect.height / parseFloat(cs.height);
      return {
        testid: shell.getAttribute("data-testid")!, depth: shell.getAttribute("data-depth"), frame: shell.getAttribute("data-frame"),
        background: rgba(cs.backgroundColor),
        backgroundImage: cs.backgroundImage,
        headingBackground: heading ? rgba(getComputedStyle(heading).backgroundColor) : null,
        headingName: heading?.querySelector(".uml-name, strong")?.textContent ?? null,
        headingRect: headingRect ? {
          x: headingRect.x, y: headingRect.y, width: headingRect.width, height: headingRect.height,
        } : null,
        borders: [
          { style: cs.borderTopStyle, color: rgba(cs.borderTopColor), screenPx: parseFloat(cs.borderTopWidth) * scaleY },
          { style: cs.borderRightStyle, color: rgba(cs.borderRightColor), screenPx: parseFloat(cs.borderRightWidth) * scaleX },
          { style: cs.borderBottomStyle, color: rgba(cs.borderBottomColor), screenPx: parseFloat(cs.borderBottomWidth) * scaleY },
          { style: cs.borderLeftStyle, color: rgba(cs.borderLeftColor), screenPx: parseFloat(cs.borderLeftWidth) * scaleX },
        ],
        rect: { x: rect.x, y: rect.y, width: rect.width, height: rect.height },
      };
    };
    const shells = [...canvas.querySelectorAll(".uml-shell, .generic-shell")];
    const allNodes = [...canvas.querySelectorAll(".react-flow__node > [data-testid]")];
    return {
      nodes: shells.map(read),
      containers: shells.filter(s => s.getAttribute("data-expanded") === "true").map(read),
      withoutDepth: allNodes.filter(s => !/^\d+$/.test(s.getAttribute("data-depth") ?? "")).length,
      backgroundColor: rgba(getComputedStyle(canvas).backgroundColor),
      hostBackground: token("--bg"), frameColor: token("--atlas-frame"), cardColor: token("--atlas-host-card"),
    };
  });
}

export async function attachFrames(page: Page, testInfo: TestInfo, name: string) {
  await testInfo.attach(`${name}-computed`, {
    body: JSON.stringify(await sampleFrames(page), null, 2), contentType: "application/json",
  });
  const screenshot = testInfo.outputPath(`${name}.png`);
  await page.screenshot({ path: screenshot, fullPage: true });
  await testInfo.attach(name, { path: screenshot, contentType: "image/png" });
}
