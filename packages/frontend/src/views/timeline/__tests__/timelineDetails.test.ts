import { describe, expect, it } from "vitest";
import { renderDetailFields, type TimelineElementDetails } from "../timelineDetails";

describe("renderDetailFields", () => {
  it("includes only the fields present on the element", () => {
    const details: TimelineElementDetails = { id: "a", what: "deploy-1", kind: "deployment", cost: "$0.42" };
    const fields = renderDetailFields(details);
    expect(fields.map((f) => f.label)).toEqual(["Type", "Cost"]);
    expect(fields).toEqual([
      { label: "Type", value: "deployment" },
      { label: "Cost", value: "$0.42" },
    ]);
  });

  it("returns nothing beyond what/id when no other fields apply", () => {
    const details: TimelineElementDetails = { id: "b", what: "incident-2" };
    expect(renderDetailFields(details)).toEqual([]);
  });

  it("renders every applicable field in a fixed order", () => {
    const details: TimelineElementDetails = {
      id: "c",
      what: "delivery-3",
      kind: "delivery",
      who: "agent:coder",
      duration: "4m12s",
      outcome: "succeeded",
      cost: "$1.10",
    };
    expect(renderDetailFields(details).map((f) => f.label)).toEqual([
      "Type",
      "Who",
      "Duration",
      "Outcome",
      "Cost",
    ]);
  });
});
