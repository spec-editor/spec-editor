/** @implements CON-084 -- a question without a short title shows the first line of its text, tags and plan id removed. */
import { describe, expect, it } from "vitest";
import { inboxRowParts, resolveRowElementColumn } from "../inboxRowParts";

/** @implements COM-2575 */
describe("resolveRowElementColumn", () => {
  it("shows every id from the context", () => {
    expect(resolveRowElementColumn(["COM-1", "COM-2"])).toEqual(["COM-1", "COM-2"]);
  });
  it("is empty (a dash) only when the context names no element", () => {
    expect(resolveRowElementColumn([])).toEqual([]);
    expect(resolveRowElementColumn(undefined)).toEqual([]);
  });
});

describe("inboxRowParts title fallback", () => {
  it("uses the first line of the text with no routing tag and no plan id", () => {
    const text = "[team:delivery][CON-071] acceptance keeps failing in PLAN-CON-071-0a1b2c3d\nsecond line";
    const parts = inboxRowParts("", text);
    expect(parts.title).toBe("acceptance keeps failing in");
    expect(parts.title).not.toMatch(/\[|PLAN-/);
    expect(parts.routing).toEqual(["team:delivery"]);
    expect(parts.elementId).toBe("CON-071");
  });

  it("keeps a short title as is", () => {
    expect(inboxRowParts("CON-071: acceptance keeps failing after 4 rounds — AC-10", "[team:delivery] body").title).toBe(
      "CON-071: acceptance keeps failing after 4 rounds — AC-10",
    );
  });
});
