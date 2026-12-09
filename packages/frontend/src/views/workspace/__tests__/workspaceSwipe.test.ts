/**
 * @implements SCR-020
 */
import { describe, expect, it } from "vitest";
import { swipeDirection } from "../workspaceSwipe";

describe("swipeDirection", () => {
  it("returns null below the pixel threshold", () => {
    expect(swipeDirection(30, 0)).toBeNull();
    expect(swipeDirection(-30, 0)).toBeNull();
  });

  it("returns null when vertical travel dominates (a scroll, not a swipe)", () => {
    expect(swipeDirection(60, 50)).toBeNull();
  });

  it("returns 1 (next tab) for a leftward swipe past the threshold", () => {
    expect(swipeDirection(-80, 0)).toBe(1);
  });

  it("returns -1 (previous tab) for a rightward swipe past the threshold", () => {
    expect(swipeDirection(80, 0)).toBe(-1);
  });

  it("tolerates some vertical drift as long as horizontal travel dominates", () => {
    expect(swipeDirection(80, 20)).toBe(-1);
  });
});
