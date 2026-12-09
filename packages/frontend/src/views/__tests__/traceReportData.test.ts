import { describe, expect, it } from "vitest";
import { uiText } from "@/config/uiPresentation";
import {
  buildTraceReport,
  formatObservedShare,
  parseObservedShare,
  reportAge,
  type TraceFacts,
  type TraceGroup,
  type TraceRow,
} from "../traceReportData";
import type { ElementSummary } from "@/graph/types";

const el = (id: string, aspect: string, o: Partial<ElementSummary> = {}) =>
  ({ id, aspect, title: id, element_type: "requirement", status: "confirmed", parent: null, children: [],
    relationships: {}, derived_from: [], tags: [], attributes: {}, ...o }) as ElementSummary;
const ELS = [
  el("B-2", "modules", { attributes: { delivery_state: "released" } }),
  el("B-1", "modules", { status: "reviewed", attributes: { delivery_state: "coding" } }),
  el("R-1", "requirements"),
  el("SRC-BUG-1", "sources", { status: "draft", relationships: { violates: [{ role: "violates", target: "B-1" }] } }),
];
const FACTS: TraceFacts = {
  criteria: { "B-1": [1, 2] }, lastVerify: { "B-1": "2026-01-02" }, deadPaths: { "B-2": ["x.py"] },
  implementedBy: { "B-1": 3 }, changedAt: { "B-1": "2026-02-01", "B-2": "2025-01-01" },
};
const ORDER = ["requirements", "modules", "sources"];
const flat = (g: TraceGroup): TraceRow[] => g.children.flatMap((c) => (c.kind === "element" ? [c] : flat(c)));

describe("trace report columns", () => {
  it("fills lifecycle and relation columns", () => {
    const rows = buildTraceReport(ELS, FACTS, { methodologyOrder: ORDER }).flatMap(flat);
    const b1 = rows.find((r) => r.id === "B-1")!;
    expect([b1.delivery, b1.openDefects, b1.implementedBy, b1.criteriaPassed, b1.criteriaTotal, b1.lastVerify])
      .toEqual(["coding", ["SRC-BUG-1"], 3, 1, 2, "2026-01-02"]);
    expect(rows.find((r) => r.id === "B-2")!.stalePaths).toEqual(["x.py"]);
  });
});

describe("trace report ordering and roll-ups", () => {
  /** @implements REQ-192 */
  it("counts the displayed filtered rows, including confirmed parents, exactly once", () => {
    const elements = [
      el("P", "modules"),
      el("C", "modules", { parent: "P", attributes: { delivery_state: "coding" } }),
      el("D", "modules", { status: "draft", parent: "P" }),
      el("X", "requirements", { parent: "P" }),
    ];
    const all = buildTraceReport(elements, FACTS, { methodologyOrder: ORDER });
    const modules = all.find((g) => g.key === "modules")!;
    expect([modules.count, modules.releasedPct]).toEqual([3, 67]);
    expect(flat(modules).map((r) => r.id).sort()).toEqual(["C", "D", "P"]);
    const filtered = buildTraceReport(elements, FACTS, { methodologyOrder: ORDER, filters: { status: "confirmed" } });
    expect(filtered.map((g) => [g.count, g.releasedPct])).toEqual([[1, 100], [2, 100]]);
    const childOnly = buildTraceReport(elements, FACTS, { methodologyOrder: ORDER, filters: { delivery: "coding" } });
    expect(childOnly.map((g) => [g.count, g.releasedPct])).toEqual([[1, 100]]);
  });

  it("formats elapsed age and explains invalid or future timestamps", () => {
    const now = Date.parse("2026-10-21T12:00:00Z");
    expect(reportAge("2026-10-21T10:00:00Z", now)).toBe("2h");
    expect(reportAge("2026-10-19T12:00:00Z", now)).toBe("2d");
    expect(reportAge("unknown", now)).toBe("Invalid change timestamp");
    expect(reportAge("2026-10-22", now)).toBe("Change timestamp is in the future");
  });
  it("orders aspects by methodology, ids ascending, rolls up groups", () => {
    const t = buildTraceReport(ELS, FACTS, { methodologyOrder: ORDER });
    expect(t.map((g) => g.key)).toEqual(["requirements", "modules", "sources"]);
    expect(flat(t[1]).map((r) => r.id)).toEqual(["B-1", "B-2"]);
    expect([t[1].count, t[1].releasedPct, t[1].openDefects]).toEqual([2, 50, 1]);
  });
  it("window marks but never filters; filters narrow", () => {
    const w = buildTraceReport(ELS, FACTS, { methodologyOrder: ORDER, window: "2026-01-01" }).flatMap(flat);
    expect(w).toHaveLength(4);
    expect(w.filter((r) => r.changed).map((r) => r.id)).toEqual(["B-1"]);
    const f = buildTraceReport(ELS, FACTS, { methodologyOrder: ORDER, filters: { onlyOpenDefects: true } }).flatMap(flat);
    expect(f.map((r) => r.id)).toEqual(["SRC-BUG-1"]);
  });
  it("parses and formats journaled observed share and filters to unobserved tested elements", () => {
    const share = parseObservedShare([
      { ts: "2026-12-04T00:00:00Z", payload: { value: 0.25, observed: 1, tested: 4 } },
      { ts: "2026-12-05T00:00:00Z", payload: { value: 0.5, observed: 2, observable: 4, tested: 10 } },
    ]);
    expect(share).toEqual({ value: 0.5, observed: 2, observable: 4, tested: 10, ts: "2026-12-05T00:00:00Z" });
    expect(formatObservedShare(share!)).toBe("50% observed live (2/4 observable, 10 tested)");
    expect(formatObservedShare({ value: 1 / 3, observed: 1, tested: 3 })).toBe("33% observed live (1/3 tested)");
    expect(parseObservedShare([])).toBeNull();

    const withTested = [...ELS, el("T-1", "modules", { status: "tested" })];
    const unobserved = buildTraceReport(withTested, FACTS, {
      methodologyOrder: ORDER,
      filters: { onlyUnobservedTested: true },
    }).flatMap(flat);
    expect(unobserved.map((r) => r.id)).toEqual(["T-1"]);
  });
});

describe("CON-208 status wording names tested and defines tested and confirmed", () => {
  it.each(["dashReviewedTip", "metricsCoverageTip", "graphOnlyUncoveredTip"])("%s", (key) => {
    const tip = uiText(key);
    expect(tip).toContain("tested");
    expect(tip).toContain("Tested means acceptance criteria passed");
    expect(tip).toContain("confirmed means seen working live");
  });
});
