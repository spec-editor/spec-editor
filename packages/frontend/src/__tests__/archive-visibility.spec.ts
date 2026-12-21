/** @implements REQ-023 — full-text search and the Spec tree hide deprecated/
 * archived elements (counters included) unless "Show archive" is on. */
import { visibleLane } from "@/views/board/DeliveryBoard";
import { describe, expect, it } from "vitest";
import { filterSearchResults, isArchivedOrDeprecated, visibleOpsTree, visibleTreeElements } from "@/edit/archiveVisibility";
import { allNodeIds, buildAspectForest, flattenVisible } from "@/components/sidebar/treeModel";
import type { ElementSearchResult } from "@/edit/types";
import { parseTreeFilterStateFromSearch, serializeTreeFilterState } from "@/components/sidebar/treeFilterUrl";

const results: ElementSearchResult[] = [
  { id: "REQ-001", title: "Live", aspect: "functional", element_type: "requirement", status: "reviewed" },
  { id: "SRC-BUG-001", title: "Old bug", aspect: "sources", element_type: "source", status: "deprecated" },
  { id: "SRC-BUG-002", title: "Archived bug", aspect: "sources", element_type: "source", archived: true },
  {
    id: "SRC-DOC-001",
    title: "Archived doc",
    aspect: "sources",
    element_type: "source",
    attributes: { archived: true },
  },
];

describe("REQ-023 archive visibility in full-text search", () => {
  it("detects deprecated and archived elements", () => {
    expect(results.map(isArchivedOrDeprecated)).toEqual([false, true, true, true]);
  });

  it("hides deprecated/archived results by default", () => {
    const visible = filterSearchResults(results, "bug");
    expect(visible.map((r) => r.id)).toEqual(["REQ-001"]);
  });

  it("returns them, marked, when 'show archive' is on", () => {
    const visible = filterSearchResults(results, "bug", { showArchive: true });
    expect(visible.map((r) => [r.id, r.archived])).toEqual([
      ["REQ-001", false],
      ["SRC-BUG-001", true],
      ["SRC-BUG-002", true],
      ["SRC-DOC-001", true],
    ]);
  });

  // `search_elements` hits for an id-shaped query (the backend did the matching).
  const bugHits = results.slice(1, 3);

  it("always finds an element by its exact id, whatever the flag says", () => {
    expect(filterSearchResults(bugHits, " src-bug-002 ").map((r) => [r.id, r.archived])).toEqual([
      ["SRC-BUG-002", true],
    ]);
    expect(filterSearchResults(bugHits, "SRC-BUG-001", { showArchive: false }).map((r) => r.id)).toEqual([
      "SRC-BUG-001",
    ]);
  });

  it("does not leak archived elements on a partial id match", () => {
    expect(filterSearchResults(bugHits, "SRC-BUG-00")).toEqual([]);
  });
});

describe("REQ-023 'Show archive' toggle in the Spec tree URL", () => {
  it("defaults off and round-trips through the URL", () => {
    expect(parseTreeFilterStateFromSearch("").showArchive).toBe(false);
    const on = { ...parseTreeFilterStateFromSearch(""), showArchive: true };
    const search = serializeTreeFilterState(on, "?view=x");
    expect(search).toBe("?view=x&archive=1");
    expect(parseTreeFilterStateFromSearch(search).showArchive).toBe(true);
    expect(serializeTreeFilterState({ ...on, showArchive: false }, search)).toBe("?view=x");
  });
});

describe("REQ-023 Spec tree hides deprecated/archived and counts the same set", () => {
  const tree = [
    { id: "REQ-010", aspect: "functional", status: "reviewed", parent: null },
    { id: "REQ-011", aspect: "functional", status: "draft", parent: "REQ-010" },
    { id: "REQ-012", aspect: "functional", status: "deprecated", parent: "REQ-010" },
    { id: "REQ-013", aspect: "functional", status: "reviewed", parent: "REQ-010", archived: true },
    { id: "REQ-020", aspect: "functional", status: "deprecated", parent: null },
    { id: "REQ-021", aspect: "functional", status: "reviewed", parent: "REQ-020" },
  ];

  // What `ElementTree` renders for one aspect: group badge = element count,
  // node badge = that node's children, rows = the fully expanded forest.
  const view = (showArchive: boolean) => {
    const els = visibleTreeElements(tree, { showArchive });
    const forest = buildAspectForest(els, "functional");
    const rows = flattenVisible(forest, allNodeIds(forest));
    return {
      groupCount: els.filter((e) => e.aspect === "functional").length,
      rowIds: rows.map((n) => n.el.id),
      nodeCounts: Object.fromEntries(rows.map((n) => [n.el.id, n.children.length])),
    };
  };

  it("leaves deprecated/archived out of rows and every counter by default", () => {
    const v = view(false);
    // REQ-021's deprecated parent is hidden, so it roots itself instead of vanishing.
    expect(v.rowIds).toEqual(["REQ-010", "REQ-011", "REQ-021"]);
    expect(v.groupCount).toBe(v.rowIds.length);
    expect(v.nodeCounts["REQ-010"]).toBe(1);
  });

  it("brings them back, marked, when 'Show archive' is on", () => {
    const v = view(true);
    expect(v.rowIds).toEqual(["REQ-010", "REQ-011", "REQ-012", "REQ-013", "REQ-020", "REQ-021"]);
    expect(v.groupCount).toBe(6);
    expect(v.nodeCounts["REQ-010"]).toBe(3);
    const marked = tree.filter(isArchivedOrDeprecated).map((e) => e.id);
    expect(marked).toEqual(["REQ-012", "REQ-013", "REQ-020"]);
  });

  it("fallback: without an archive flag the decision is by status alone", () => {
    const noIndex = tree.map(({ archived: _a, ...e }) => e);
    expect(visibleTreeElements(noIndex).map((e) => e.id)).toEqual(["REQ-010", "REQ-011", "REQ-013", "REQ-021"]);
  });

  it("reveals an exact-id deprecated match when showArchive is false while hiding others and partial queries", () => {
    const exact = visibleTreeElements(tree, { showArchive: false, query: " req-020 " });
    expect(exact.map((e) => e.id)).toEqual(["REQ-010", "REQ-011", "REQ-020", "REQ-021"]);

    const partial = visibleTreeElements(tree, { showArchive: false, query: "REQ-02" });
    expect(partial.map((e) => e.id)).toEqual(["REQ-010", "REQ-011", "REQ-021"]);
  });
});

describe("REQ-023 Ops tree hides deprecated/archived and counts leaves only", () => {
  const groups = [
    {
      key: "sources",
      subgroups: {
        incoming: [
          { id: "SRC-BUG-100", status: "draft" },
          { id: "SRC-BUG-101", status: "deprecated" },
        ],
        closed: [{ id: "SRC-BUG-102", status: "reviewed", archived: true }],
      },
    },
    {
      key: "requirements",
      items: [
        { id: "REQ-100", status: "reviewed" },
        { id: "REQ-101", status: "reviewed", attributes: { archived: true } },
      ],
    },
  ];

  it("leaves deprecated/archived out of every root node and its counter by default", () => {
    const [sources, reqs] = visibleOpsTree(groups);
    expect(sources.subgroups.incoming.map((e) => e.id)).toEqual(["SRC-BUG-100"]);
    expect(sources.subgroups.closed).toEqual([]);
    expect(sources.count).toBe(1);
    expect(reqs.items.map((e) => e.id)).toEqual(["REQ-100"]);
    expect(reqs.count).toBe(1);
  });

  it("brings them back, marked, when 'Show archive' is on", () => {
    const [sources, reqs] = visibleOpsTree(groups, { showArchive: true });
    // Counter = leaf elements (3), not subgroups (2).
    expect(sources.count).toBe(3);
    expect(reqs.count).toBe(2);
    expect(reqs.items.map((e) => [e.id, e.archived])).toEqual([
      ["REQ-100", false],
      ["REQ-101", true],
    ]);
    expect(sources.subgroups.closed.map((e) => [e.id, e.archived])).toEqual([["SRC-BUG-102", true]]);
  });

  it("fallback: without an archive flag the Ops tree decides by status alone", () => {
    const [sources] = visibleOpsTree([{ key: "sources", items: [{ id: "A", status: "draft" }, { id: "B", status: "deprecated" }, { id: "C", status: "reviewed" }] }]);
    expect(sources.items.map((e) => e.id)).toEqual(["A", "C"]);
    expect(sources.count).toBe(2);
  });
});

describe("REQ-023 delivery board lanes", () => {
  const lane = {
    lane: "coding",
    count: 3,
    rows: [
      { element: "TASK-1", source: null, plan: null, where_now: { state: "x" }, last_plan_event: null, next_step: null, question_id: null },
      { element: "TASK-2", source: null, plan: null, where_now: { state: "x" }, last_plan_event: null, next_step: null, question_id: null, status: "deprecated" },
      { element: "TASK-3", source: null, plan: null, where_now: { state: "x" }, last_plan_event: null, next_step: null, question_id: null, archived: true },
    ],
  };
  it("hides them and counts the filtered rows by default", () => {
    const v = visibleLane(lane);
    expect(v.rows.map((r) => r.element)).toEqual(["TASK-1"]);
    expect(v.count).toBe(1);
  });
  it("shows them all when 'Show archive' is on", () => {
    expect(visibleLane(lane, true).count).toBe(3);
  });
});
