import { expect } from "@playwright/test";
import { test, openAtlasFrames, sampleFrames, attachFrames, type FrameSample } from "./atlas-frames.js";

/**
 * Nested Atlas containers are drawn as UML frames in both themes: leaves keep
 * the blue card fill, containers are unfilled with a header band, model
 * containers have a solid border, presentation groups a dashed one, and every
 * node carries data-depth.
 *
 * @implements REQ-230
 */
for (const theme of ["light", "dark"] as const) {
  test(`atlas expanded containers are UML frames, leaves blue, ${theme} theme @atlas-uml-frames`, async ({ page, frameModelIds }, testInfo) => {
    test.setTimeout(120_000);
    const scene = await openAtlasFrames(page, theme, frameModelIds);
    await attachFrames(page, testInfo, `atlas-uml-frames-${theme}`);
    const samples = await sampleFrames(page);
    const byTestId = (id: string) => samples.nodes.find(n => n.testid === id)!;
    const aspect = byTestId((await scene.aspect.getAttribute("data-testid"))!);
    const container = byTestId((await scene.container.getAttribute("data-testid"))!);
    const leaf = byTestId((await scene.leaf.getAttribute("data-testid"))!);

    expect(samples.withoutDepth, "every rendered node has a nonnegative data-depth").toBe(0);
    expect([aspect.depth, container.depth, leaf.depth]).toEqual(["0", "1", "2"]);
    expect([aspect.frame, container.frame, leaf.frame]).toEqual(["group", "model", null]);
    expect(samples.backgroundColor).toEqual(samples.hostBackground);
    for (const [frame, style] of [[aspect, "dashed"], [container, "solid"]] as const) {
      expect(frame.background[3], `${frame.testid} body is transparent`).toBe(0);
      expect(frame.backgroundImage, `${frame.testid} body has no image fill`).toBe("none");
      expect(frame.headingBackground, `${frame.testid} header exists`).not.toBeNull();
      expect(frame.headingBackground![3], `${frame.testid} header band is filled`).toBeGreaterThan(0);
      expect(frame.headingName, `${frame.testid} header carries its name`).toMatch(/\S/);
      expect(frame.headingRect, `${frame.testid} header has rendered bounds`).not.toBeNull();
      expect(frame.headingRect!.height, `${frame.testid} header band is visible`).toBeGreaterThan(0);
      expect(frame.headingRect!.width / frame.rect.width, `${frame.testid} header spans the frame`).toBeGreaterThan(0.95);
      for (const border of frame.borders) {
        expect(border.style, `${frame.testid} border style`).toBe(style);
        expect(border.screenPx, `${frame.testid} border is visible`).toBeGreaterThan(0);
        expect(border.color, `${frame.testid} uses the theme frame token`).toEqual(samples.frameColor);
      }
    }
    expect(container.headingName).toBe("Atlas frame test container");
    expect(leaf.headingName).toBe("Atlas frame test leaf");
    expect(leaf.background, "leaf keeps the host blue card fill").toEqual(samples.cardColor);
    expect(leaf.backgroundImage, "leaf has no image obscuring its blue fill").toBe("none");
    const [red, green, blue, alpha] = leaf.background;
    expect(alpha).toBe(255);
    expect(blue, "blue exceeds red").toBeGreaterThan(red);
    expect(blue, "blue exceeds green").toBeGreaterThan(green);

    // React Flow nodes are siblings in the DOM; their rendered rectangles
    // prove visual nesting rather than accepting unrelated depth labels.
    const contains = (parent: FrameSample, child: FrameSample) => {
      expect(child.rect.x).toBeGreaterThan(parent.rect.x);
      expect(child.rect.y).toBeGreaterThan(parent.rect.y);
      expect(child.rect.y, `${child.testid} leaves its parent's header band visible`)
        .toBeGreaterThanOrEqual(parent.headingRect!.y + parent.headingRect!.height);
      expect(child.rect.x + child.rect.width).toBeLessThan(parent.rect.x + parent.rect.width);
      expect(child.rect.y + child.rect.height).toBeLessThan(parent.rect.y + parent.rect.height);
    };
    contains(aspect, container);
    contains(container, leaf);

    // Recolour both frame kinds and header bands through the theme token;
    // hard-coded colours that match a default palette cannot pass.
    const custom = theme === "light" ? [0, 110, 80, 255] : [255, 200, 90, 255];
    await page.addStyleTag({ content: `.se-atlas { --se-atlas-frame: rgb(${custom.slice(0, 3).join(", ")}) !important; }` });
    const recoloured = await sampleFrames(page);
    for (const original of [aspect, container]) {
      const changed = recoloured.nodes.find(n => n.testid === original.testid)!;
      for (const border of changed.borders) expect(border.color).toEqual(custom);
      expect(changed.headingBackground).not.toEqual(original.headingBackground);
      expect(changed.background[3]).toBe(0);
    }
    const unchangedLeaf = recoloured.nodes.find(n => n.testid === leaf.testid)!;
    expect(unchangedLeaf.background, "frame token changes preserve the leaf card fill").toEqual(leaf.background);
    expect(unchangedLeaf.backgroundImage).toBe("none");
  });
}
