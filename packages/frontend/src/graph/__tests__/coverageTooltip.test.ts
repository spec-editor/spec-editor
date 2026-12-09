/** @implements WID-142 — coverage-tooltip: which part of the coverage a tile names as missing. */
import { describe, expect, it } from "vitest";
import { buildGraph } from "../model";
import { missingParts } from "../aspectHealth";
import type { ElementSummary } from "../../types";

function req(id: string, relationships: ElementSummary["relationships"] = {}): ElementSummary {
  return {
    id,
    aspect: "user_scenarios",
    element_type: "requirement",
    title: id,
    status: "confirmed",
    parent: null,
    children: [],
    relationships,
    derived_from: [],
    tags: [],
    attributes: {},
  };
}

describe("coverage-tooltip missing part", () => {
  const elements = [
    req("R-CODE-ONLY"),
    req("R-TEST-ONLY", { tested_by: [{ role: "tested_by", target: "T-1" }] }),
    req("R-BOTH-MISSING"),
    req("R-COMPLETE", { tested_by: [{ role: "tested_by", target: "T-1" }] }),
    { ...req("T-1"), aspect: "tests", element_type: "test" },
  ];
  const model = buildGraph(elements);
  const missing = missingParts(elements, model, new Set(["R-CODE-ONLY", "R-COMPLETE"]));

  it("names test when only the test is missing", () => {
    expect(missing.get("R-CODE-ONLY")).toBe("test");
  });
  it("names code when only the code is missing", () => {
    expect(missing.get("R-TEST-ONLY")).toBe("code");
  });
  it("names both when neither code nor test exists", () => {
    expect(missing.get("R-BOTH-MISSING")).toBe("both");
  });
  it("names no missing part when code and test exist", () => {
    expect(missing.get("R-COMPLETE")).toBe("none");
  });
});
