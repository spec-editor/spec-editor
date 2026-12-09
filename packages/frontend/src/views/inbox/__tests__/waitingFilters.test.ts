/**
 * @implements WID-046
 *
 * Acceptance tests for the "what's waiting for me" filters (WID-046 AC-5, AC-6).
 */
import { describe, expect, it } from "vitest";
import {
  createDefaultInboxFilterState,
  filterInboxRows,
  getAvailableInboxSourceKinds,
  type InboxFilterableRow,
} from "../inboxFilters";
import { parseInboxFilterStateFromSearch, serializeInboxFilterState } from "../inboxFilterUrl";

const rows: InboxFilterableRow[] = [
  { id: "r1", kind: "question", sourceKind: "run" },
  { id: "r2", kind: "question", sourceKind: "agent" },
  { id: "r3", kind: "gate", sourceKind: "delivery-element" },
  { id: "r4", kind: "blocked", sourceKind: "delivery-element" },
  { id: "r5", kind: "failed", sourceKind: "run" },
  { id: "r6", kind: "answered-closed", sourceKind: "run" },
];

describe("waitingFilters", () => {
  it("type and source AND", () => {
    const defaults = createDefaultInboxFilterState();
    expect(filterInboxRows(rows, defaults).count).toBe(5);
    expect(filterInboxRows(rows, defaults).rows.map((r) => r.id)).not.toContain("r6");

    const narrowed = { ...defaults, kinds: ["question", "failed"] as typeof defaults.kinds, sources: ["run"] as typeof defaults.sources };
    expect(filterInboxRows(rows, narrowed).rows.map((r) => r.id)).toEqual(["r1", "r5"]);

    expect(getAvailableInboxSourceKinds(rows)).toEqual(["run", "agent", "delivery-element"]);
  });

  it("address round trip", () => {
    const state = {
      ...createDefaultInboxFilterState(),
      kinds: ["question", "answered-closed"] as ReturnType<typeof createDefaultInboxFilterState>["kinds"],
      sources: ["run", "agent"] as ReturnType<typeof createDefaultInboxFilterState>["sources"],
    };
    const search = serializeInboxFilterState(state, "?time=run&media=image&view=timeline");
    const params = new URLSearchParams(search);
    expect(params.get("time")).toBe("run");
    expect(params.get("media")).toBe("image");
    expect(params.get("view")).toBe("timeline");
    expect(parseInboxFilterStateFromSearch(search)).toEqual(state);
  });

  it("answered-closed is shown only when selected, and sources need a matching row", () => {
    const defaults = createDefaultInboxFilterState();
    const withClosed = { ...defaults, kinds: [...defaults.kinds, "answered-closed" as const] };
    expect(filterInboxRows(rows, withClosed).count).toBe(6);
    const noSource: InboxFilterableRow[] = [{ id: "x", kind: "gate" }];
    expect(filterInboxRows(noSource, { ...defaults, sources: ["run"] }).count).toBe(0);
    expect(getAvailableInboxSourceKinds([{ id: "y", kind: "gate" }])).toEqual([]);
  });

  it("invalid address params fall back field by field", () => {
    const defaults = createDefaultInboxFilterState();
    const parsed = parseInboxFilterStateFromSearch("?inboxKinds=bogus&inboxSources=agent");
    expect(parsed.kinds).toEqual(defaults.kinds);
    expect(parsed.sources).toEqual(["agent"]);
    expect(parseInboxFilterStateFromSearch("")).toEqual(defaults);
  });
});
