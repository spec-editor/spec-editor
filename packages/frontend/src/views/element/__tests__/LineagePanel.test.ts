import { describe, expect, it } from "vitest";
import { lineageRows } from "../LineagePanel";

const el = (id: string, fields: Record<string, unknown> = {}) => ({ id, ...fields });

describe("text view lineage context", () => {
  it("uses only explicit parent and child links regardless of list order", () => {
    const rows = lineageRows([
      el("UNRELATED"),
      el("CHILD", { parent: "SOURCE" }),
      el("SOURCE", { parent: "PARENT", children: ["CHILD"] }),
      el("PARENT", { children: ["SOURCE"] }),
    ], "SOURCE");
    expect(rows.parents.map((e) => e.id)).toEqual(["PARENT"]);
    expect(rows.children.map((e) => e.id)).toEqual(["CHILD"]);
    expect(rows.siblings).toEqual([]);
  });

  it("returns no unrelated records when the selected element has no lineage", () => {
    expect(lineageRows([el("OTHER"), el("SOURCE")], "SOURCE")).toEqual({
      parents: [], siblings: [], children: [],
    });
  });

  it("hides archived lineage records by default", () => {
    const rows = lineageRows([
      el("PARENT", { status: "confirmed", children: ["SOURCE", "OLD"] }),
      el("SOURCE", { parent: "PARENT", children: ["CHILD", "OLD"] }),
      el("CHILD", { status: "confirmed" }),
      el("OLD", { status: "deprecated" }),
    ], "SOURCE");
    expect(rows.parents.map((e) => e.id)).toEqual(["PARENT"]);
    expect(rows.siblings).toEqual([]);
    expect(rows.children.map((e) => e.id)).toEqual(["CHILD"]);
  });
});
