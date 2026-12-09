/**
 * @implements FIE-022 — the field contract as the persistence layer holds
 * it: the three enumerated values with `active` as the capture default, the
 * transition table (`active` ⇄ `obsolete`, both into `removed`, nothing out
 * of `removed`), the verbatim round trip through storage, the one-time
 * schema migration, and the single-field idempotent removal write.
 *
 * Every ordered pair of the enum is stated once, with its verdict — legal,
 * idempotent no-op or rejected — so no pair is left untested; each pair the
 * contract accepts is then written, reloaded and checked field by field, which
 * is where the loss-free guarantee (captured context, transcript, binding
 * candidates, occurrence count and `captured_at` unchanged) is pinned. Board
 * filtering and the failure/rollback/retry path are exercised end to end in
 * `__tests__/breakpointLifecycleBoard.test.tsx`.
 */
import { describe, expect, it, vi } from "vitest";
import {
  ALLOWED_TRANSITIONS,
  BreakpointLifecycleWriteError,
  DEFAULT_LIFECYCLE_STATE,
  LEGACY_LIFECYCLE_FIELD,
  LIFECYCLE_STATES,
  LIFECYCLE_STATE_FIELD,
  REMOVE_TOOL,
  createBreakpointLifecycleStore,
  isAllowedTransition,
  isLifecycleState,
  isListedOnBoard,
  isTerminalLifecycleState,
  migrateLifecycleState,
  needsLifecycleStateMigration,
  readLifecycleState,
  validateTransition,
  writeLifecycleState,
  type BreakpointRecordLifecycleState,
} from "../breakpointLifecycleState";

const CAPTURE = {
  screen: "/checkout",
  captures: [{ at: "2026-09-01T10:00:00Z" }],
  occurrences: 3,
  captured_at: "2026-09-01T10:00:00Z",
};

describe("lifecycle_state enum and default (FIE-022)", () => {
  it("enumerates exactly active, obsolete and removed, and defaults to active", () => {
    expect(LIFECYCLE_STATES).toEqual(["active", "obsolete", "removed"]);
    expect(DEFAULT_LIFECYCLE_STATE).toBe("active");
  });

  it("accepts only the enumerated values", () => {
    for (const state of LIFECYCLE_STATES) expect(isLifecycleState(state)).toBe(true);
    for (const other of ["deleted", "", "Active", null, undefined, 1]) {
      expect(isLifecycleState(other)).toBe(false);
    }
  });
});

describe("the transition table (FIE-022)", () => {
  it("allows active ⇄ obsolete and both into removed", () => {
    expect(ALLOWED_TRANSITIONS.active).toEqual(["obsolete", "removed"]);
    expect(ALLOWED_TRANSITIONS.obsolete).toEqual(["active", "removed"]);
    for (const [from, to] of [
      ["active", "obsolete"],
      ["obsolete", "active"],
      ["active", "removed"],
      ["obsolete", "removed"],
    ] as [BreakpointRecordLifecycleState, BreakpointRecordLifecycleState][]) {
      expect(isAllowedTransition(from, to)).toBe(true);
      expect(validateTransition(from, to)).toBe(to);
    }
  });

  it("makes removed terminal — nothing leads out of it", () => {
    expect(ALLOWED_TRANSITIONS.removed).toEqual([]);
    expect(isTerminalLifecycleState("removed")).toBe(true);
    expect(isTerminalLifecycleState("active")).toBe(false);
    expect(isTerminalLifecycleState("obsolete")).toBe(false);
    for (const target of ["active", "obsolete"] as BreakpointRecordLifecycleState[]) {
      expect(isAllowedTransition("removed", target)).toBe(false);
      expect(() => validateTransition("removed", target)).toThrow(/not an allowed/);
    }
  });

  it("accepts a write of the state the record already holds, removed included", () => {
    for (const state of LIFECYCLE_STATES) {
      expect(validateTransition(state, state)).toBe(state);
      // …and that is not a transition, so the table does not list it.
      expect(isAllowedTransition(state, state)).toBe(false);
    }
  });

  it("rejects a value outside the enum", () => {
    expect(() => validateTransition("active", "deleted")).toThrow(/must be one of/);
  });
});

/** What the field contract says about one ordered pair of its values:
 * `legal` — a declared transition; `noop` — a write of the state the record
 * already holds, accepted as idempotent; `illegal` — rejected. */
type TransitionVerdict = "legal" | "noop" | "illegal";

/** EVERY ordered pair of the three values, so no pair is left unstated: the
 * four declared transitions, the three idempotent re-writes and the two ways
 * out of `removed` that do not exist. */
const TRANSITION_PAIRS: [
  BreakpointRecordLifecycleState,
  BreakpointRecordLifecycleState,
  TransitionVerdict,
][] = [
  ["active", "active", "noop"],
  ["active", "obsolete", "legal"],
  ["active", "removed", "legal"],
  ["obsolete", "active", "legal"],
  ["obsolete", "obsolete", "noop"],
  ["obsolete", "removed", "legal"],
  ["removed", "active", "illegal"],
  ["removed", "obsolete", "illegal"],
  ["removed", "removed", "noop"],
];

describe("every transition pair of the enum (FIE-022)", () => {
  it("states a verdict for all nine ordered pairs of the three values", () => {
    expect(TRANSITION_PAIRS).toHaveLength(LIFECYCLE_STATES.length * LIFECYCLE_STATES.length);
    const pairs = TRANSITION_PAIRS.map(([from, to]) => `${from}->${to}`);
    expect(new Set(pairs).size).toBe(pairs.length);
    for (const from of LIFECYCLE_STATES) {
      for (const to of LIFECYCLE_STATES) expect(pairs).toContain(`${from}->${to}`);
    }
  });

  for (const [from, to, verdict] of TRANSITION_PAIRS) {
    it(`${from} → ${to} is ${verdict}`, () => {
      // The table lists declared transitions only: a re-write of the same
      // state is accepted without being one.
      expect(isAllowedTransition(from, to)).toBe(verdict === "legal");
      if (verdict === "illegal") {
        expect(() => validateTransition(from, to)).toThrow(/not an allowed/);
        // …and the only illegal pairs are the ones leaving the terminal state.
        expect(isTerminalLifecycleState(from)).toBe(true);
      } else {
        expect(validateTransition(from, to)).toBe(to);
      }
    });
  }

  it("rejects every value outside the enum, whichever state the record is in", () => {
    for (const from of LIFECYCLE_STATES) {
      for (const bad of ["deleted", "", "Active", "ACTIVE", null, undefined, 0, {}, ["active"]]) {
        expect(() => validateTransition(from, bad)).toThrow(/must be one of/);
      }
    }
  });
});

/** A captured record carrying every field FIE-022 promises a transition
 * leaves alone: the captured context, the dialogue transcript, the binding
 * candidates, the occurrence count and `captured_at`. */
const RECORD: Record<string, unknown> = {
  id: "SRC-BP-7",
  title: "Checkout total is wrong",
  context: { screen: "/checkout", element_path: "div#total", snapshot: "4dc8581" },
  screenshot_url: "/captures/SRC-BP-7.png",
  transcript: [
    { id: "t1", author: "owner", text: "the total ignores the discount" },
    { id: "t2", author: "analyst", text: "which discount?" },
  ],
  binding_candidates: [
    { element_id: "WID-019", score: 0.82, confirmed: false },
    { element_id: "CON-005", score: 0.41, confirmed: false },
  ],
  occurrence_count: 3,
  captured_at: "2026-09-01T10:00:00Z",
};

/** A storage round trip: what the record reads back as after a reload. */
function reload(fields: Record<string, unknown>): Record<string, unknown> {
  return JSON.parse(JSON.stringify(fields)) as Record<string, unknown>;
}

describe("persistence across every write the contract accepts (FIE-022)", () => {
  const WRITABLE = TRANSITION_PAIRS.filter(([, , verdict]) => verdict !== "illegal");

  for (const [from, to, verdict] of WRITABLE) {
    it(`persists ${from} → ${to} (${verdict}) and survives a reload`, () => {
      const stored = { ...RECORD, [LIFECYCLE_STATE_FIELD]: from };
      const written = writeLifecycleState(stored, validateTransition(from, to));
      const reloaded = reload(written);

      expect(readLifecycleState(reloaded)).toBe(to);
      expect(reloaded[LIFECYCLE_STATE_FIELD]).toBe(to);
      // The record is the capture plus that one field — nothing added, nothing
      // dropped, and in the same order it was stored in.
      expect(reloaded).toEqual({ ...RECORD, [LIFECYCLE_STATE_FIELD]: to });
      expect(Object.keys(reloaded)).toEqual(Object.keys(stored));
      // The stored record itself is never mutated, so a write that does not
      // land cannot leave a half-applied record behind.
      expect(stored).toEqual({ ...RECORD, [LIFECYCLE_STATE_FIELD]: from });
    });

    it(`changes no other field on ${from} → ${to}`, () => {
      const stored = { ...RECORD, [LIFECYCLE_STATE_FIELD]: from };
      const reloaded = reload(writeLifecycleState(stored, validateTransition(from, to)));

      for (const field of [
        "id",
        "title",
        "context",
        "screenshot_url",
        "transcript",
        "binding_candidates",
        "occurrence_count",
        "captured_at",
      ]) {
        expect(JSON.stringify(reloaded[field])).toBe(JSON.stringify(RECORD[field]));
      }
    });
  }

  it("re-writes removed onto an already-removed record as a whole-record no-op", () => {
    const stored = { ...RECORD, [LIFECYCLE_STATE_FIELD]: "removed" };
    const once = writeLifecycleState(stored, validateTransition("removed", "removed"));
    const twice = writeLifecycleState(once, "removed");

    expect(once).toEqual(stored);
    expect(twice).toEqual(stored);
    // …and the retry's record still reloads as removed, so retrying is safe.
    expect(readLifecycleState(reload(twice))).toBe("removed");
  });

  it("reloads a removed record as removed rather than as the capture default", () => {
    const removed = reload(writeLifecycleState({ ...RECORD, [LIFECYCLE_STATE_FIELD]: "active" }, "removed"));
    expect(readLifecycleState(removed)).toBe("removed");
    expect(readLifecycleState(reload(removed))).toBe("removed");
  });
});

describe("the board-listing rule (FIE-022, CON-011)", () => {
  it("lists an active record under either lifecycle filter", () => {
    expect(isListedOnBoard("active")).toBe(true);
    expect(isListedOnBoard("active", false)).toBe(true);
    expect(isListedOnBoard("active", true)).toBe(true);
  });

  it("lists an obsolete record only while Show obsolete is on", () => {
    expect(isListedOnBoard("obsolete")).toBe(false);
    expect(isListedOnBoard("obsolete", false)).toBe(false);
    expect(isListedOnBoard("obsolete", true)).toBe(true);
  });

  it("never lists a removed record, in any lifecycle filter", () => {
    for (const showObsolete of [false, true]) {
      expect(isListedOnBoard("removed", showObsolete)).toBe(false);
    }
    expect(isListedOnBoard("removed")).toBe(false);
  });

  it("lists exactly the board states, so the enum and the board cannot drift", () => {
    expect(LIFECYCLE_STATES.filter((state) => isListedOnBoard(state, true))).toEqual([
      "active",
      "obsolete",
    ]);
  });
});

describe("the storage mapping (FIE-022)", () => {
  it("round-trips every value verbatim, removed included", () => {
    for (const state of LIFECYCLE_STATES) {
      const fields = writeLifecycleState(CAPTURE, state);
      expect(fields[LIFECYCLE_STATE_FIELD]).toBe(state);
      expect(readLifecycleState(fields)).toBe(state);
    }
  });

  it("writes that one field and leaves every other one untouched", () => {
    const fields = writeLifecycleState({ ...CAPTURE, lifecycle_state: "active" }, "removed");
    expect(fields).toEqual({ ...CAPTURE, lifecycle_state: "removed" });
    // The input is not mutated: a failed write cannot leave a half-applied record.
    expect(CAPTURE).toEqual({
      screen: "/checkout",
      captures: [{ at: "2026-09-01T10:00:00Z" }],
      occurrences: 3,
      captured_at: "2026-09-01T10:00:00Z",
    });
  });

  it("reads a record that predates the field, or carries junk, as the default", () => {
    expect(readLifecycleState(null)).toBe("active");
    expect(readLifecycleState({})).toBe("active");
    expect(readLifecycleState({ lifecycle_state: "deleted" })).toBe("active");
    // No runtime fallback to the field's former name (REQ-010).
    expect(readLifecycleState({ lifecycle: "obsolete" })).toBe("active");
  });
});

describe("the one-time schema migration (FIE-022, REQ-010)", () => {
  it("moves a legacy value under the current field and drops the legacy key", () => {
    const row = { ...CAPTURE, [LEGACY_LIFECYCLE_FIELD]: "removed" };
    expect(needsLifecycleStateMigration(row)).toBe(true);
    const migrated = migrateLifecycleState(row);
    expect(migrated[LIFECYCLE_STATE_FIELD]).toBe("removed");
    expect(migrated[LEGACY_LIFECYCLE_FIELD]).toBeNull();
    expect(readLifecycleState(migrated)).toBe("removed");
  });

  it("backfills a record that carries no lifecycle value at all", () => {
    expect(needsLifecycleStateMigration(CAPTURE)).toBe(true);
    expect(migrateLifecycleState(CAPTURE)[LIFECYCLE_STATE_FIELD]).toBe("active");
  });

  it("is idempotent and keeps a record that already carries exactly one field", () => {
    const row = { ...CAPTURE, [LIFECYCLE_STATE_FIELD]: "removed" };
    expect(needsLifecycleStateMigration(row)).toBe(false);
    expect(migrateLifecycleState(migrateLifecycleState(row))).toEqual(row);
  });
});

describe("removeBreakpoint(id) — the single-field idempotent write", () => {
  function store(payload: unknown) {
    const callToolJson = vi.fn().mockResolvedValue(payload);
    return { callToolJson, store: createBreakpointLifecycleStore({ callToolJson }) };
  }

  it("writes lifecycle_state = removed through one call and nothing else", async () => {
    const { callToolJson, store: s } = store({
      id: "SRC-BP-7",
      lifecycle: "removed",
      previous: "active",
      changed: true,
    });

    await expect(s.removeBreakpoint("SRC-BP-7")).resolves.toEqual({
      id: "SRC-BP-7",
      lifecycleState: "removed",
      previous: "active",
      changed: true,
    });
    expect(callToolJson).toHaveBeenCalledTimes(1);
    expect(callToolJson).toHaveBeenCalledWith(REMOVE_TOOL, { id: "SRC-BP-7", by: "human:web" });
  });

  it("removes an obsolete breakpoint the same way", async () => {
    const { store: s } = store({ id: "SRC-BP-8", lifecycle: "removed", previous: "obsolete", changed: true });
    await expect(s.removeBreakpoint("SRC-BP-8")).resolves.toMatchObject({
      previous: "obsolete",
      lifecycleState: "removed",
    });
  });

  it("succeeds when the record is already removed (a retry is idempotent)", async () => {
    const { store: s } = store({ id: "SRC-BP-7", lifecycle: "removed", previous: "removed", changed: false });
    await expect(s.removeBreakpoint("SRC-BP-7")).resolves.toEqual({
      id: "SRC-BP-7",
      lifecycleState: "removed",
      previous: "removed",
      changed: false,
    });
  });

  it("reports a storage failure as retryable and a refusal as not", async () => {
    const failed = store({ error: "disk full", error_kind: "storage", retryable: true });
    await expect(failed.store.removeBreakpoint("SRC-BP-7")).rejects.toMatchObject({
      message: "disk full",
      retryable: true,
    });

    const refused = store({ error: "unknown breakpoint", error_kind: "rejected", retryable: false });
    await expect(refused.store.removeBreakpoint("SRC-BP-7")).rejects.toMatchObject({
      message: "unknown breakpoint",
      retryable: false,
    });
  });

  it("reports a dropped call as retryable, since the write is idempotent", async () => {
    const callToolJson = vi.fn().mockRejectedValue(new Error("connection lost"));
    const s = createBreakpointLifecycleStore({ callToolJson });

    await expect(s.removeBreakpoint("SRC-BP-7")).rejects.toBeInstanceOf(BreakpointLifecycleWriteError);
    await expect(s.removeBreakpoint("SRC-BP-7")).rejects.toMatchObject({
      message: "connection lost",
      retryable: true,
    });
  });

  it("fails without a client rather than reporting a removal that never happened", async () => {
    const s = createBreakpointLifecycleStore(null);
    await expect(s.removeBreakpoint("SRC-BP-7")).rejects.toMatchObject({ retryable: true });
  });
});
