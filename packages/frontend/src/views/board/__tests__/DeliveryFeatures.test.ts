/**
 * @implements CON-171 — stage, progress, where now and waits for of a Features row.
 * @implements CON-173 — filters and the Done today fold.
 * @implements CON-174 — the Backlog.
 */
import { describe, expect, it, vi } from "vitest";
import { writeOwnerAttrs } from "../ownerRank";
import { uiText } from "@/config/uiPresentation";
import {
  buildFeatureRows,
  deriveReleaseGroup,
  groupFeaturesByRelease,
  splitFeatures,
  DEFAULT_FILTERS,
  UNASSIGNED_RELEASE,
} from "../featureRows";
import { pathChain } from "../pathChain";
import { whereNowLabel } from "../DeliveryBoard";

const row = (element: string, over: Record<string, unknown> = {}) => ({
  element, source: "SRC-1", plan: null, where_now: { state: "waiting" }, last_plan_event: null, next_step: "claim_task", question_id: null, ...over,
});

const LANES = [
  { lane: "coding", rows: [row("A", { where_now: { state: "waiting", blocked_by: ["X", "Y"] } })] },
  { lane: "testing", rows: [row("B", { status: "confirmed" }), row("C", { status: "confirmed" }), row("H", { acceptance_target: false })] },
  { lane: "analysis", rows: [row("SRC-1", { title: "Feature one" })] },
];

describe("DeliveryFeatures", () => {
  it("stage progress where now waits for", () => {
    const [f] = buildFeatureRows(LANES as never);
    expect(f.stage).toBe("Analysis");
    const [g] = buildFeatureRows(LANES.slice(0, 2) as never);
    expect(g.stage).toBe("Coding");
    expect(`${g.confirmed} of ${g.total}`).toBe("2 of 3");
    expect(g.whereNow).toBe(whereNowLabel({ state: "waiting", blocked_by: ["X", "Y"] }, ["A", "SRC-1", null]));
    expect(g.waitsFor).toBe(2);
  });

  it("tested stage and progress", () => {
    const lanes = [{ lane: "testing", rows: [row("A", { status: "confirmed" }), row("B", { status: "tested" }), row("C", { status: "tested" })] }];
    const rows = buildFeatureRows(lanes as never);
    const [f] = rows;
    expect(f.stage).toBe("Tested");
    expect(f.confirmed).toBe(1);
    expect(f.tested).toBe(2);
    expect(f.total).toBe(3);
    const chain = pathChain(f, rows);
    expect(chain.steps.find((s) => s.key === "Tested")?.label).toBe("Tested");
    expect(chain.steps.find((s) => s.key === "Tested")?.state).toBe("running");
    expect(splitFeatures(rows, { ...DEFAULT_FILTERS, stage: "Tested" }).table).toHaveLength(1);
    expect(splitFeatures(rows, { ...DEFAULT_FILTERS, stage: "Coding" }).table).toHaveLength(0);
  });

  it("filters and folds done today", () => {
    const now = new Date();
    const rows = buildFeatureRows([
      { lane: "testing", rows: [row("D", { source: "SRC-BUG-2", status: "confirmed", confirmed_at: now.toISOString() }), row("E", { source: "SRC-3" }), row("F", { source: "SRC-4", owner_approved: false })] },
    ] as never, now);
    const s = splitFeatures(rows, { show: "all", type: "all", search: "", stage: "all" });
    expect(s.doneToday.map((r) => r.id)).toEqual(["SRC-BUG-2"]);
    expect(s.table.map((r) => r.id)).toEqual(["SRC-3"]);
    expect(s.backlog.map((r) => r.id)).toEqual(["SRC-4"]);
    expect(splitFeatures(rows, { show: "all", type: "bug", search: "", stage: "all" }).table).toEqual([]);
    expect(splitFeatures(rows, { show: "open", type: "all", search: "src-3", stage: "all" }).table).toHaveLength(1);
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

describe("DeliveryFeatures release grouping", () => {
  it("derives release groups from explicit release, tags, and title prefixes", () => {
    expect(deriveReleaseGroup("2.0", [], "Any title")).toBe("Release 2.0");
    expect(deriveReleaseGroup("Release 2.1", ["release-2.0"], "2.0.1: ignored")).toBe("Release 2.1");
    expect(deriveReleaseGroup(null, ["bug", "release-2.0.1"], "Fix something")).toBe("Release 2.0.1");
    expect(deriveReleaseGroup(null, ["2.0.1"], "Fix something")).toBe("Release 2.0.1");
    expect(deriveReleaseGroup(null, ["release-2.0"], "Feature")).toBe("Release 2.0");
    expect(deriveReleaseGroup(null, [], "RELEASE 2.0: Polish extensions")).toBe("Release 2.0");
    expect(deriveReleaseGroup(null, [], "Next version (2.0.1): speed up board")).toBe("Release 2.0.1");
    expect(deriveReleaseGroup(null, ["next-version"], "Future work")).toBe("Next version");
    expect(deriveReleaseGroup(null, ["backlog"], "Later idea")).toBe("Backlog");
    expect(deriveReleaseGroup(null, ["bug"], "Unlabelled bug")).toBeNull();
  });

  it("groups features in semver order with rolled-up confirmed/tested/total counts", () => {
    const lanes = [
      {
        lane: "coding",
        rows: [
          row("C1", { source: "SRC-1", title: "2.0.1: Later fix", tags: ["release-2.0.1"], status: "tested" }),
          row("C2", { source: "SRC-2", title: "RELEASE 2.0: Blocker", tags: ["release-2.0"], status: "confirmed" }),
          row("C3", { source: "SRC-2", title: "RELEASE 2.0: Blocker", tags: ["release-2.0"], status: "tested" }),
          row("C4", { source: "SRC-3", title: "General cleanup", tags: ["bug"] }),
          row("C5", { source: "SRC-4", title: "AFTER RELEASE: nice to have", tags: ["next-version"] }),
        ],
      },
    ];
    const features = buildFeatureRows(lanes as never);
    const groups = groupFeaturesByRelease(features);
    expect(groups.map((g) => g.label)).toEqual(["Release 2.0", "Release 2.0.1", "Next version", UNASSIGNED_RELEASE]);
    expect(groups[0]).toMatchObject({ label: "Release 2.0", confirmed: 1, tested: 1, total: 2 });
    expect(groups[1]).toMatchObject({ label: "Release 2.0.1", confirmed: 0, tested: 1, total: 1 });
  });
});

describe("writeOwnerAttrs", () => {
  it("writes owner_rank and owner_paused on sources and skips non-source elements", async () => {
    const callToolJson = vi.fn();
    const mcp = { callToolJson } as never;

    callToolJson.mockResolvedValueOnce({
      aspect: "sources",
      element_type: "source",
      title: "Bug source",
      derived_from: ["MOD-1"],
      attributes: { signature: "sig-1" },
    });
    callToolJson.mockResolvedValueOnce({});
    await writeOwnerAttrs(mcp, "SRC-BUG-1", { owner_rank: 5, owner_paused: false });
    expect(callToolJson).toHaveBeenCalledTimes(2);
    expect(callToolJson).toHaveBeenNthCalledWith(2, "write_element", {
      id: "SRC-BUG-1",
      intent: "update",
      aspect: "sources",
      element_type: "source",
      title: "Bug source",
      derived_from: ["MOD-1"],
      attributes: { signature: "sig-1", owner_rank: 5, owner_paused: false },
    });

    callToolJson.mockClear();
    callToolJson.mockResolvedValueOnce({
      aspect: "non_functional",
      element_type: "requirement",
      title: "NFR",
      derived_from: [],
      attributes: {},
    });
    await writeOwnerAttrs(mcp, "REQ-140", { owner_rank: 1, owner_paused: false });
    expect(callToolJson).toHaveBeenCalledTimes(1);
    expect(callToolJson).toHaveBeenCalledWith("read_element", { element_id: "REQ-140" });

    callToolJson.mockReset();
    callToolJson.mockRejectedValueOnce(new Error("Element with ID 'MOD-1' not found"));
    await writeOwnerAttrs(mcp, "MOD-1", { owner_rank: 2, owner_paused: false }, { bestEffort: true });
    expect(callToolJson).toHaveBeenCalledTimes(1);

    callToolJson.mockReset();
    callToolJson.mockResolvedValueOnce({
      aspect: "sources",
      element_type: "source",
      title: "Live child",
      derived_from: [],
      attributes: {},
    });
    callToolJson.mockRejectedValueOnce(new Error("live_child_of_deprecated_parent"));
    await writeOwnerAttrs(mcp, "SRC-1320", { owner_rank: 2, owner_paused: false }, { bestEffort: true });
    expect(callToolJson).toHaveBeenCalledTimes(2);

    callToolJson.mockReset();
    callToolJson.mockRejectedValueOnce(new Error("Element with ID 'MOD-1' not found"));
    await expect(
      writeOwnerAttrs(mcp, "MOD-1", { owner_rank: 2, owner_paused: false }),
    ).rejects.toThrow("MOD-1");
  });
});
