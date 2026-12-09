import { describe, it, expect } from "vitest";
import { selectOpenDefects, openDefectsTooltip } from "../openDefects";

describe("open defect selector", () => {
  const nodes = [
    { id: "SRC-BUG-1", status: "confirmed" },
    { id: "SRC-BUG-2", status: "confirmed" },
    { id: "SRC-BUG-3", status: "deprecated" },
    { id: "A", status: "confirmed" },
    { id: "B", status: "draft" },
  ];
  const open = selectOpenDefects(nodes, [["A", "SRC-BUG-1"], ["B", "SRC-BUG-2"]]);
  it("ignores bugs whose derived elements are all settled, and deprecated bugs", () => {
    expect([...open.keys()]).toEqual(["SRC-BUG-2"]);
  });
  it("names the delivery stage in the tooltip", () => {
    expect(openDefectsTooltip(["SRC-BUG-2"], open)).toBe("SRC-BUG-2 (plan)");
    expect(selectOpenDefects([{ id: "SRC-BUG-9", status: "draft" }], []).get("SRC-BUG-9")?.stage).toBe("analysis");
  });
});
