import { describe, expect, it } from "vitest";
import { buildAspectChart, compareWhen, findMissingLinks, MISSING } from "../TraceAspectDiagram";

const rels = [
  { name: "implements", source_aspects: ["modules"], target_aspects: ["requirements"] },
  { name: "realized_by", source_aspects: ["requirements"], target_aspects: ["implementation"] },
];
const el = (id: string, aspect: string, targets: string[] = []) => ({
  id,
  aspect,
  relationships: targets.length ? { implements: targets.map((target) => ({ target })) } : undefined,
});

describe("trace chart missing link rule", () => {
  const all = [el("REQ-1", "requirements"), el("REQ-2", "requirements"), el("REQ-3", "requirements"), el("MOD-1", "modules", ["REQ-2"])];

  it("a code binding counts as a link to Implementation (Code)", () => {
    expect([...findMissingLinks(all, rels, new Set(["REQ-1"]))].sort()).toEqual(["REQ-3"]);
  });

  it("expected neighbours come from source_aspects and target_aspects", () => {
    expect(findMissingLinks([el("X-1", "other")], rels, new Set()).size).toBe(0);
    expect(findMissingLinks([el("REQ-9", "requirements")], rels, new Set()).has("REQ-9")).toBe(true);
  });

  it("the missing-link set is only elements with neither a relationship nor a binding", () => {
    expect([...findMissingLinks(all, rels, new Set())].sort()).toEqual(["REQ-1", "REQ-3"]);
  });

  it("the chart puts them in the missing segment", () => {
    const order = [{ name: "requirements", title: "Requirements" }, { name: "modules", title: "Modules" }];
    const bar = buildAspectChart(order, all, rels, new Set(["REQ-1"])).bars[0];
    expect(bar.segments.find((s) => s.type === MISSING)?.ids).toEqual(["REQ-3"]);
  });
});

describe("shared formatWhen", () => {
  it("is the board formatter, not a second copy", async () => {
    const board = await import("@/views/board/DeliveryColumns");
    const src = (await import("node:fs")).readFileSync(new URL("../TraceAspectDiagram.tsx", import.meta.url), "utf8");
    expect(src).toMatch(/import \{[^}]*formatWhen[^}]*\} from "@\/views\/board\/DeliveryColumns"/);
    expect(src).not.toMatch(/function formatWhen|toLocaleString/);
    expect(board.formatWhen("not a date")).toBe("not a date");
    expect(board.formatWhen("2025-12-31T23:32:00")).toBe("31.12 23:32");
  });
});

describe("CON-167 Traces dates", () => {
  it("formats ISO through formatWhen with ISO and age in the title", async () => {
    const { formatWhen, whenTitle } = await import("@/views/board/DeliveryColumns");
    expect(formatWhen("2026-03-05T09:07:00")).toBe("05.03 09:07");
    expect(whenTitle("2026-03-05T09:07:00", Date.parse("2026-03-05T09:44:00"))).toContain("2026-03-05T09:07:00 (");
  });

  it("sorts across months and years by timestamp, not text", () => {
    const v = ["2026-02-01T10:00:00", "2025-12-31T23:32:00", "2026-01-15T08:00:00", "2025-03-01T00:00:00"];
    expect([...v].sort(compareWhen)).toEqual(["2025-03-01T00:00:00", "2025-12-31T23:32:00", "2026-01-15T08:00:00", "2026-02-01T10:00:00"]);
    // displayed text "01.02" < "15.01" < "31.12" would give the wrong order
  });

  it("passes non-timestamps through unchanged", async () => {
    const { formatWhen } = await import("@/views/board/DeliveryColumns");
    expect(formatWhen("")).toBe("");
    expect(formatWhen("n/a")).toBe("n/a");
  });
});
