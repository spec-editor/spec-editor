import { describe, expect, it } from "vitest";
import {
  MAX_SCALE,
  MIN_SCALE,
  clampScale,
  fitTransform,
  panBy,
  toCssTransform,
  zoomAtPoint,
  zoomByFactor,
  zoomByWheel,
} from "../viewport";

describe("clampScale", () => {
  it("passes through values already in range", () => {
    expect(clampScale(1)).toBe(1);
    expect(clampScale(2.5)).toBe(2.5);
  });

  it("clamps below MIN_SCALE", () => {
    expect(clampScale(0.001)).toBe(MIN_SCALE);
    expect(clampScale(-5)).toBe(MIN_SCALE);
  });

  it("clamps above MAX_SCALE", () => {
    expect(clampScale(100)).toBe(MAX_SCALE);
  });

  it("non-finite input falls back to 1", () => {
    expect(clampScale(NaN)).toBe(1);
    expect(clampScale(Infinity)).toBe(1);
    expect(clampScale(-Infinity)).toBe(1);
  });
});

describe("zoomAtPoint", () => {
  it("keeps the given point fixed while changing scale", () => {
    const current = { scale: 1, x: 0, y: 0 };
    const next = zoomAtPoint(current, { x: 100, y: 50 }, 2);
    expect(next.scale).toBe(2);
    // content-space point was (100,50)/1 = (100,50); new pan keeps it under (100,50)
    expect(next.x).toBe(100 - 100 * 2);
    expect(next.y).toBe(50 - 50 * 2);
  });

  it("clamps the requested scale to MAX_SCALE", () => {
    const next = zoomAtPoint({ scale: 1, x: 0, y: 0 }, { x: 10, y: 10 }, 100);
    expect(next.scale).toBe(MAX_SCALE);
  });

  it("clamps the requested scale to MIN_SCALE", () => {
    const next = zoomAtPoint({ scale: 1, x: 0, y: 0 }, { x: 10, y: 10 }, 0.0001);
    expect(next.scale).toBe(MIN_SCALE);
  });

  it("is a no-op on position when the point coincides with the origin and scale is unchanged", () => {
    const current = { scale: 1.5, x: 20, y: -10 };
    const next = zoomAtPoint(current, { x: 20, y: -10 }, 1.5);
    expect(next).toEqual(current);
  });
});

describe("zoomByWheel", () => {
  it("negative deltaY (scroll up) zooms in", () => {
    const current = { scale: 1, x: 0, y: 0 };
    const next = zoomByWheel(current, { x: 0, y: 0 }, -10);
    expect(next.scale).toBeCloseTo(1.1, 5);
  });

  it("positive deltaY (scroll down/away) zooms out", () => {
    const current = { scale: 1, x: 0, y: 0 };
    const next = zoomByWheel(current, { x: 0, y: 0 }, 10);
    expect(next.scale).toBeCloseTo(0.9, 5);
  });

  it("respects a custom sensitivity", () => {
    const current = { scale: 1, x: 0, y: 0 };
    const next = zoomByWheel(current, { x: 0, y: 0 }, -10, 0.05);
    expect(next.scale).toBeCloseTo(1.5, 5);
  });
});

describe("zoomByFactor", () => {
  it("multiplies the current scale", () => {
    const current = { scale: 2, x: 0, y: 0 };
    const next = zoomByFactor(current, { x: 0, y: 0 }, 1.5);
    expect(next.scale).toBeCloseTo(3, 5);
  });

  it("clamps an overshooting factor to MAX_SCALE", () => {
    const current = { scale: 2, x: 0, y: 0 };
    const next = zoomByFactor(current, { x: 0, y: 0 }, 10);
    expect(next.scale).toBe(MAX_SCALE);
  });

  it("keeps the anchor point fixed", () => {
    const current = { scale: 1, x: 5, y: 5 };
    const next = zoomByFactor(current, { x: 50, y: 50 }, 2);
    const contentX = (50 - 5) / 1;
    const contentY = (50 - 5) / 1;
    expect(next.x).toBeCloseTo(50 - contentX * 2, 5);
    expect(next.y).toBeCloseTo(50 - contentY * 2, 5);
  });
});

describe("panBy", () => {
  it("translates without touching scale", () => {
    const current = { scale: 1.75, x: 10, y: -3 };
    expect(panBy(current, 5, 7)).toEqual({ scale: 1.75, x: 15, y: 4 });
  });
});

describe("fitTransform", () => {
  it("fits a wider-than-tall content into a container, centered", () => {
    const t = fitTransform({ width: 200, height: 100 }, { width: 100, height: 100 });
    expect(t.scale).toBe(1); // min(200/100, 100/100, MAX_SCALE) = 1
    expect(t.x).toBe(50); // (200 - 100*1) / 2
    expect(t.y).toBe(0); // (100 - 100*1) / 2
  });

  it("picks the more constraining axis", () => {
    const t = fitTransform({ width: 100, height: 100 }, { width: 200, height: 50 });
    expect(t.scale).toBeCloseTo(0.5, 5); // min(100/200, 100/50) = 0.5
    expect(t.x).toBeCloseTo(0, 5);
    expect(t.y).toBeCloseTo(37.5, 5);
  });

  it("subtracts padding from both sides before fitting", () => {
    const t = fitTransform({ width: 110, height: 110 }, { width: 100, height: 100 }, MAX_SCALE, 5);
    expect(t.scale).toBe(1);
    expect(t.x).toBe(5);
    expect(t.y).toBe(5);
  });

  it("caps the scale at the given maxScale even if the container has room", () => {
    const t = fitTransform({ width: 1000, height: 1000 }, { width: 10, height: 10 }, 3);
    expect(t.scale).toBe(3);
    expect(t.x).toBe(485); // (1000 - 10*3) / 2
    expect(t.y).toBe(485);
  });

  it("never divides by zero for degenerate content", () => {
    expect(fitTransform({ width: 100, height: 100 }, { width: 0, height: 0 })).toEqual({
      scale: 1,
      x: 0,
      y: 0,
    });
  });
});

describe("toCssTransform", () => {
  it("formats translate+scale", () => {
    expect(toCssTransform({ scale: 1.5, x: 12, y: 34 })).toBe(
      "translate(12px, 34px) scale(1.5)",
    );
  });

  it("formats the identity transform", () => {
    expect(toCssTransform({ scale: 1, x: 0, y: 0 })).toBe(
      "translate(0px, 0px) scale(1)",
    );
  });
});
