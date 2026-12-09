import { expect } from "@playwright/test";
import { test, openAtlasFrames, sampleFrames, attachFrames, type Rgba } from "./atlas-frames.js";

const luminance = (rgb: number[]) => rgb.slice(0, 3).map(channel => {
  const value = channel / 255;
  return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
}).reduce((sum, value, index) => sum + value * [0.2126, 0.7152, 0.0722][index], 0);

/** Composite translucent borders before applying the WCAG sRGB formula. */
const contrast = (border: Rgba, background: Rgba) => {
  const alpha = border[3] / 255;
  const rendered = border.slice(0, 3).map((channel, i) => channel * alpha + background[i] * (1 - alpha));
  const [hi, lo] = [luminance(rendered), luminance(background)].sort((a, b) => b - a);
  return (hi + 0.05) / (lo + 0.05);
};

/**
 * The frame border keeps at least 3:1 contrast to the canvas background in the
 * light and the dark theme; aspect frames are 2 px, deeper frames 1 px.
 *
 * @implements REQ-230
 */
for (const theme of ["light", "dark"] as const) {
  test(`atlas frame border contrast and width, ${theme} theme @atlas-frame-contrast`, async ({ page, frameModelIds }, testInfo) => {
    test.setTimeout(120_000);
    const { aspect, container } = await openAtlasFrames(page, theme, frameModelIds);
    await attachFrames(page, testInfo, `atlas-frame-contrast-${theme}`);
    const samples = await sampleFrames(page);
    const aspectId = await aspect.getAttribute("data-testid");
    const containerId = await container.getAttribute("data-testid");
    expect(samples.containers.map(frame => frame.testid)).toEqual(expect.arrayContaining([aspectId, containerId]));
    expect(samples.backgroundColor[3], "contrast background must be opaque").toBe(255);
    const measurements = samples.containers.map(frame => ({
      testid: frame.testid, depth: frame.depth,
      borders: frame.borders.map(border => ({ ...border, ratio: contrast(border.color, samples.backgroundColor) })),
    }));
    await testInfo.attach(`atlas-contrast-ratios-${theme}`, {
      body: JSON.stringify(measurements, null, 2), contentType: "application/json",
    });
    for (const frame of measurements) {
      // The renderer compensates zoom, but Chrome snaps computed widths to device pixels: allow sub-pixel slack, still separating 2 px from 1 px.
      const expectedWidth = frame.depth === "0" ? 2 : 1;
      for (const [side, border] of frame.borders.entries()) {
        const label = `${frame.testid}, depth ${frame.depth}, side ${side}`;
        expect(border.ratio, `${label} border contrast >= 3:1`).toBeGreaterThanOrEqual(3);
        expect(["solid", "dashed"]).toContain(border.style);
        expect(Math.abs(border.screenPx - expectedWidth), `${label} frame width is ${expectedWidth}px`).toBeLessThanOrEqual(0.5);
      }
    }
  });
}
