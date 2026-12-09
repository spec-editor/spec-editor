import { describe, expect, it } from "vitest";
import { truncateCapsuleLabel } from "../capsuleLabel";

describe("truncateCapsuleLabel", () => {
  it("returns the full label when it fits", () => {
    expect(truncateCapsuleLabel("v1.4.0", 200)).toBe("v1.4.0");
  });

  it("truncates with an ellipsis when the label overflows the width", () => {
    const result = truncateCapsuleLabel("v1.4.0 (bd03074)", 40, { avgCharPx: 6 });
    expect(result.endsWith("…")).toBe(true);
    expect(result.length).toBeLessThan("v1.4.0 (bd03074)".length);
  });

  it("returns an empty string below the minimum width", () => {
    expect(truncateCapsuleLabel("v1.4.0", 5, { avgCharPx: 6.5 })).toBe("");
  });

  it("returns just an ellipsis when less than one character would fit", () => {
    const result = truncateCapsuleLabel("v1.4.0", 6, { avgCharPx: 6.5, minWidthPx: 0 });
    expect(result).toBe("…");
  });

  it("returns an empty string for an empty label", () => {
    expect(truncateCapsuleLabel("", 100)).toBe("");
  });

  it("respects a custom minWidthPx", () => {
    expect(truncateCapsuleLabel("v1", 10, { minWidthPx: 20 })).toBe("");
    expect(truncateCapsuleLabel("v1", 10, { minWidthPx: 5, avgCharPx: 5 })).toBe("v1");
  });
});
