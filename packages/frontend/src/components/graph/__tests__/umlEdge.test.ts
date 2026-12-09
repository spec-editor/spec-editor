import { describe, expect, it } from "vitest";
import { umlEnds } from "../edges/UmlEdge";

describe("uml edge notation", () => {
  it("draws each relationship kind in its UML notation", () => {
    expect(umlEnds("uml-class", "extends").target).toBe("triangle");
    expect(umlEnds("uml-class", "contains").source).toBe("diamond");
    expect(umlEnds("uml-class", "aggregates").source).toBe("hollow-diamond");
    expect(umlEnds("uml-class", "associates")).toMatchObject({ multiplicities: true, target: "none" });
    expect(umlEnds("uml-class", "depends_on")).toMatchObject({ dashed: true, target: "arrow" });
  });
});
