/**
 * @implements WID-046
 */
import { describe, expect, it } from "vitest";
import {
  createDefaultInboxFilterState,
  DEFAULT_INBOX_FILTER_KINDS,
  filterInboxRows,
  getAvailableInboxSourceKinds,
  type InboxFilterableRow,
} from "../inboxFilters";

const ROWS: InboxFilterableRow[] = [
  { id: "q-1", kind: "question", sourceKind: "run" },
  { id: "g-1", kind: "gate", sourceKind: "agent" },
  { id: "b-1", kind: "blocked", sourceKind: "delivery-element" },
  { id: "f-1", kind: "failed", sourceKind: "run" },
  { id: "a-1", kind: "answered-closed", sourceKind: "agent" },
];

describe("createDefaultInboxFilterState", () => {
  it("defaults kinds to every active kind, excluding answered-closed", () => {
    const state = createDefaultInboxFilterState();
    expect(state.kinds).toEqual([...DEFAULT_INBOX_FILTER_KINDS]);
    expect(state.kinds).not.toContain("answered-closed");
  });

  it("defaults sources to no restriction", () => {
    expect(createDefaultInboxFilterState().sources).toEqual([]);
  });
});

describe("getAvailableInboxSourceKinds", () => {
  it("derives only the source kinds present in the given rows", () => {
    expect(getAvailableInboxSourceKinds(ROWS)).toEqual(["run", "agent", "delivery-element"]);
    expect(getAvailableInboxSourceKinds(ROWS.filter((r) => r.sourceKind === "run"))).toEqual(["run"]);
  });

  it("returns an empty list when no rows have a source kind", () => {
    expect(getAvailableInboxSourceKinds([{ id: "x", kind: "question" }])).toEqual([]);
  });
});

describe("filterInboxRows", () => {
  it("applies the default filter state, hiding answered-closed rows", () => {
    const { rows, count } = filterInboxRows(ROWS, createDefaultInboxFilterState());
    expect(rows.map((r) => r.id)).toEqual(["q-1", "g-1", "b-1", "f-1"]);
    expect(count).toBe(4);
  });

  it("filters by kind only when sources is empty", () => {
    const { rows } = filterInboxRows(ROWS, { kinds: ["question", "gate"], sources: [], query: "", handled: false, team: false });
    expect(rows.map((r) => r.id)).toEqual(["q-1", "g-1"]);
  });

  it("combines kind and source filters with AND", () => {
    const { rows, count } = filterInboxRows(ROWS, {
      kinds: [...DEFAULT_INBOX_FILTER_KINDS],
      sources: ["run"],
      query: "",
     
      handled: false,
      team: false,
    });
    expect(rows.map((r) => r.id)).toEqual(["q-1", "f-1"]);
    expect(count).toBe(2);
  });

  it("returns no rows when the kind selection is empty", () => {
    const { rows, count } = filterInboxRows(ROWS, { kinds: [], sources: [], query: "", handled: false, team: false });
    expect(rows).toEqual([]);
    expect(count).toBe(0);
  });

  it("excludes rows without a source kind once a source filter is active", () => {
    const rowsWithUnknownSource: InboxFilterableRow[] = [...ROWS, { id: "q-2", kind: "question" }];
    const { rows } = filterInboxRows(rowsWithUnknownSource, {
      kinds: [...DEFAULT_INBOX_FILTER_KINDS],
      sources: ["run"],
      query: "",
     
      handled: false,
      team: false,
    });
    expect(rows.map((r) => r.id)).not.toContain("q-2");
  });
});
