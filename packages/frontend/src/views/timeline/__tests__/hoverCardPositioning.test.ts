import { describe, expect, it } from "vitest";
import { computeHoverCardPosition } from "../hoverCardPositioning";

describe("computeHoverCardPosition", () => {
  const viewport = { width: 1000, height: 800 };
  const card = { width: 200, height: 100 };

  it("places the card below-right of the cursor when there is room", () => {
    const pos = computeHoverCardPosition({ x: 400, y: 300 }, card, viewport);
    expect(pos.left).toBeGreaterThan(400);
    expect(pos.top).toBeGreaterThan(300);
  });

  it("flips left when there is no room to the right", () => {
    const pos = computeHoverCardPosition({ x: 950, y: 300 }, card, viewport);
    expect(pos.left).toBeLessThan(950);
    expect(pos.left + card.width).toBeLessThanOrEqual(viewport.width);
  });

  it("flips above when there is no room below", () => {
    const pos = computeHoverCardPosition({ x: 400, y: 780 }, card, viewport);
    expect(pos.top).toBeLessThan(780);
  });

  it("never places the card outside the viewport on any edge", () => {
    for (const cursor of [
      { x: 0, y: 0 },
      { x: 1000, y: 0 },
      { x: 0, y: 800 },
      { x: 1000, y: 800 },
    ]) {
      const pos = computeHoverCardPosition(cursor, card, viewport);
      expect(pos.left).toBeGreaterThanOrEqual(0);
      expect(pos.top).toBeGreaterThanOrEqual(0);
      expect(pos.left + card.width).toBeLessThanOrEqual(viewport.width);
      expect(pos.top + card.height).toBeLessThanOrEqual(viewport.height);
    }
  });

  it("clamps rather than overflows when the card is larger than the viewport", () => {
    const pos = computeHoverCardPosition({ x: 10, y: 10 }, { width: 2000, height: 2000 }, viewport);
    expect(pos.left).toBeGreaterThanOrEqual(0);
    expect(pos.top).toBeGreaterThanOrEqual(0);
  });
});
