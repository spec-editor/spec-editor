/** @implements CON-088 @implements WID-143 */
import { describe, it, expect } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { CardColumns, formatWhen, whenTitle } from "../DeliveryColumns";

describe("delivery board columns", () => {
  it("lane renders plain cards (WID-143)", () => {
    const html = renderToStaticMarkup(
      createElement(CardColumns, {
        selectedId: "REQ-1",
        columns: [
          {
            id: "coding",
            title: "Coding",
            count: 1,
            cards: [
              {
                id: "REQ-1",
                title: "Login",
                whereNow: "working",
              },
            ],
          },
          { id: "testing", title: "Testing", count: 0, cards: [] },
        ],
      }),
    );
    expect(html).toContain('data-testid="delivery-lane-coding"');
    expect(html).toContain('data-testid="delivery-lane-testing"');
    expect(html).not.toContain("<table");
    for (const t of ["REQ-1", "Login", "working"]) {
      expect(html).toContain(t);
    }
    expect(html).toContain("card-selected");
  });

  it("timestamp helpers format locale time with ISO and relative age in tooltip", () => {
    const iso = "2026-10-11T10:00:00.123Z";
    const now = Date.parse(iso) + 2 * 3600000;
    expect(whenTitle(iso, now)).toBe(`${iso} (2 h ago)`);
    expect(formatWhen(iso)).not.toContain(iso);
  });
});
