import { describe, expect, it } from "vitest";
import { createScaleMapping } from "../scaleMapping";
import { brushRangeFromPixels, fitDomain, panByPixels, zoomAtPixel } from "../viewportInteractions";

describe("zoomAtPixel", () => {
  it("keeps the time under the pivot pixel fixed on screen", () => {
    const scale = createScaleMapping(0, 100_000, 1000); // 100s over 1000px
    const pivotPx = 300;
    const pivotTime = scale.pixelToTime(pivotPx);

    const zoomed = zoomAtPixel(scale, pivotPx, 0.5);
    const zoomedScale = createScaleMapping(zoomed.domainStart, zoomed.domainEnd, 1000);
    expect(zoomedScale.pixelToTime(pivotPx)).toBeCloseTo(pivotTime, 6);
  });

  it("shrinks the span when zooming in (factor < 1)", () => {
    const scale = createScaleMapping(0, 100_000, 1000);
    const zoomed = zoomAtPixel(scale, 300, 0.5);
    expect(zoomed.domainEnd - zoomed.domainStart).toBeCloseTo(50_000, 6);
  });

  it("grows the span when zooming out (factor > 1)", () => {
    const scale = createScaleMapping(0, 100_000, 1000);
    const zoomed = zoomAtPixel(scale, 300, 2);
    expect(zoomed.domainEnd - zoomed.domainStart).toBeCloseTo(200_000, 6);
  });

  it("clamps to minSpanMs when zooming in past the floor", () => {
    const scale = createScaleMapping(0, 2000, 1000); // 2s span
    const zoomed = zoomAtPixel(scale, 500, 0.01, { minSpanMs: 1000 });
    expect(zoomed.domainEnd - zoomed.domainStart).toBe(1000);
  });

  it("clamps to maxSpanMs when zooming out past the ceiling", () => {
    const scale = createScaleMapping(0, 1000, 1000);
    const zoomed = zoomAtPixel(scale, 500, 100, { maxSpanMs: 5000 });
    expect(zoomed.domainEnd - zoomed.domainStart).toBe(5000);
  });

  it("holds still on a degenerate scale", () => {
    const scale = createScaleMapping(0, 0, 1000);
    expect(zoomAtPixel(scale, 300, 0.5)).toEqual({ domainStart: 0, domainEnd: 0 });
  });
});

describe("panByPixels", () => {
  it("shifts the domain backward when dragging right (positive deltaPx)", () => {
    const scale = createScaleMapping(0, 100_000, 1000); // 100ms/px
    const panned = panByPixels(scale, 100);
    expect(panned.domainStart).toBeCloseTo(-10_000, 6);
    expect(panned.domainEnd).toBeCloseTo(90_000, 6);
  });

  it("shifts the domain forward when dragging left (negative deltaPx)", () => {
    const scale = createScaleMapping(0, 100_000, 1000);
    const panned = panByPixels(scale, -100);
    expect(panned.domainStart).toBeCloseTo(10_000, 6);
    expect(panned.domainEnd).toBeCloseTo(110_000, 6);
  });

  it("preserves the span", () => {
    const scale = createScaleMapping(0, 100_000, 1000);
    const panned = panByPixels(scale, 250);
    expect(panned.domainEnd - panned.domainStart).toBeCloseTo(100_000, 6);
  });

  it("is a no-op on a degenerate scale", () => {
    const scale = createScaleMapping(0, 0, 1000);
    expect(panByPixels(scale, 100)).toEqual({ domainStart: 0, domainEnd: 0 });
  });
});

describe("brushRangeFromPixels", () => {
  it("converts pixel endpoints to a time range", () => {
    const scale = createScaleMapping(0, 100_000, 1000);
    const range = brushRangeFromPixels(scale, 200, 600);
    expect(range).toEqual({ start: 20_000, end: 60_000 });
  });

  it("normalizes reversed drag direction (right-to-left)", () => {
    const scale = createScaleMapping(0, 100_000, 1000);
    const range = brushRangeFromPixels(scale, 600, 200);
    expect(range).toEqual({ start: 20_000, end: 60_000 });
  });
});

describe("fitDomain", () => {
  it("returns the full range unchanged when it's already wide enough", () => {
    expect(fitDomain(1000, 50_000)).toEqual({ domainStart: 1000, domainEnd: 50_000 });
  });

  it("expands a degenerate range around its center to minSpanMs", () => {
    const fit = fitDomain(5000, 5000, 1000);
    expect(fit.domainEnd - fit.domainStart).toBe(1000);
    expect((fit.domainStart + fit.domainEnd) / 2).toBe(5000);
  });
});
