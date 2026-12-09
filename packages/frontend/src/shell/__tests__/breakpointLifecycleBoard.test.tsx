// @vitest-environment jsdom
/**
 * Integration test for the `lifecycle_state` field as the board SEES it: a
 * Breakpoints-column harness rendered over a fake storage, driven through the
 * real shell contract — the transition guard and the single-field write
 * (`shell/breakpointLifecycleState.ts`), the toggle target resolver
 * (`shell/breakpointObsoleteToggleOutcome.ts`) and the removal flow
 * (`shell/breakpointRemoval.ts`).
 *
 * @implements FIE-022 — the two clauses no pure unit test can reach: board
 * filtering ("only `active` and `obsolete` records are listed on the Pipeline
 * board; `removed` records are retained in storage but never rendered in any
 * lifecycle filter") and the failure/rollback/retry path — a write that does
 * not land leaves the record, the card and the active-only count exactly as
 * they were, and the retry re-issues the same write with no second
 * confirmation, safely, because writing `removed` onto an already-`removed`
 * record is an accepted no-op. Every transition here goes through the real
 * guard and the real write, so the loss-free guarantee is asserted against
 * what storage actually holds afterwards.
 *
 * The column is a minimal harness, not the Pipeline view: what is under test
 * is the contract every board renders its lifecycle filter from.
 */
import { act, useCallback, useMemo, useState, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  ACTIVE_LIFECYCLE_STATE,
  REMOVED_LIFECYCLE_STATE,
  createBreakpointLifecycleStore,
  isListedOnBoard,
  readLifecycleState,
  validateTransition,
  writeLifecycleState,
  type BreakpointLifecycleClient,
  type BreakpointRecordFields,
  type BreakpointRecordLifecycleState,
} from "@/shell/breakpointLifecycleState";
import { resolveObsoleteToggleTarget } from "@/shell/breakpointObsoleteToggleOutcome";
import { lifecycleToggleLabel } from "@/shell/breakpointRemoval";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

// ── the fake storage ────────────────────────────────────────────────────

/** One captured record, carrying every field a transition must leave alone. */
function row(id: string, title: string, state: BreakpointRecordLifecycleState): BreakpointRecordFields {
  return {
    id,
    title,
    context: { screen: "/checkout", element_path: `div#${id}`, snapshot: "4dc8581" },
    transcript: [{ id: `${id}-t1`, author: "owner", text: "the total ignores the discount" }],
    binding_candidates: [{ element_id: "WID-019", score: 0.82, confirmed: false }],
    occurrence_count: 3,
    captured_at: "2026-09-01T10:00:00Z",
    lifecycle_state: state,
  };
}

interface Db {
  rows: Record<string, BreakpointRecordFields>;
  /** Forces the next write to fail, as a storage/network outage would. */
  fail: boolean;
  /** How many writes were attempted — a retry is a second one. */
  writes: number;
}

function db(): Db {
  return {
    rows: {
      "BP-1": row("BP-1", "Checkout total is wrong", "active"),
      "BP-2": row("BP-2", "Stale price badge", "obsolete"),
      "BP-3": row("BP-3", "Already removed", "removed"),
    },
    fail: false,
    writes: 0,
  };
}

/** The write every path in this test goes through: the real guard, the real
 * single-field write, and nothing else touched. */
function write(store: Db, id: string, target: BreakpointRecordLifecycleState): void {
  store.writes += 1;
  if (store.fail) throw new Error("storage unavailable");
  const current = readLifecycleState(store.rows[id]);
  store.rows[id] = writeLifecycleState(store.rows[id], validateTransition(current, target));
}

/** The MCP transport `createBreakpointLifecycleStore` removes through. */
function client(store: Db): BreakpointLifecycleClient {
  const callToolJson = async (_tool: string, args: Record<string, unknown>) => {
    const id = String(args.id);
    const previous = readLifecycleState(store.rows[id]);
    write(store, id, REMOVED_LIFECYCLE_STATE);
    return {
      id,
      lifecycle: REMOVED_LIFECYCLE_STATE,
      previous,
      changed: previous !== REMOVED_LIFECYCLE_STATE,
    };
  };
  return { callToolJson } as unknown as BreakpointLifecycleClient;
}

// ── the harness column ──────────────────────────────────────────────────

interface PendingAction {
  id: string;
  target: BreakpointRecordLifecycleState;
  /** The write to re-issue on Retry — no second confirmation (CON-012/CON-016). */
  run: () => Promise<void>;
}

/**
 * A Breakpoints Column over `store`: the lifecycle filter ("Show obsolete",
 * default off), the active-only inbox count, the per-card lifecycle toggle and
 * Remove, and the non-blocking error with Retry a failed write leaves behind.
 */
function Column({ store }: { store: Db }): ReactElement {
  const [showObsolete, setShowObsolete] = useState(false);
  const [, setVersion] = useState(0);
  const [failed, setFailed] = useState<{ message: string; retry: () => Promise<void> } | null>(null);
  const [pending, setPending] = useState<PendingAction | null>(null);

  const refresh = useCallback(() => setVersion((v) => v + 1), []);
  const lifecycleStore = useMemo(() => createBreakpointLifecycleStore(client(store)), [store]);

  const rows = Object.values(store.rows);
  const listed = rows.filter((record) => isListedOnBoard(readLifecycleState(record), showObsolete));
  const activeCount = rows.filter((record) => readLifecycleState(record) === ACTIVE_LIFECYCLE_STATE).length;

  /** A confirmed write, from the confirmation or from Retry alike. */
  const runWrite = useCallback(
    async (attempt: () => Promise<void>, id: string) => {
      const run = async () => {
        try {
          await attempt();
          setFailed(null);
        } catch (error) {
          // Rollback: nothing was written, so the board just re-reads storage.
          setFailed({
            message: `Could not update ${id}: ${(error as Error).message}`,
            retry: run,
          });
        }
        refresh();
      };
      setPending(null);
      await run();
    },
    [refresh],
  );

  function confirmPending() {
    const action = pending;
    if (!action) return;
    void runWrite(action.run, action.id);
  }

  return (
    <div data-testid="bp-column">
      <button type="button" data-testid="toggle-filter" onClick={() => setShowObsolete((on) => !on)}>
        {showObsolete ? "Hide obsolete" : "Show obsolete"}
      </button>
      <span data-testid="inbox-count">{activeCount}</span>
      <div data-testid="cards">
        {listed.map((record) => {
          const id = String(record.id);
          const state = readLifecycleState(record);
          // The board only ever renders a non-terminal record, which is also
          // the only thing the label resolver accepts.
          const boardState = state === "obsolete" ? "obsolete" : "active";
          return (
            <div
              key={id}
              data-testid={`card-${id}`}
              className={state === "obsolete" ? "bp-pipeline-card bp-pipeline-card--muted" : "bp-pipeline-card"}
            >
              <span data-testid={`badge-${id}`}>{state}</span>
              <button
                type="button"
                data-testid={`toggle-${id}`}
                onClick={() => {
                  const target = resolveObsoleteToggleTarget(state);
                  setPending({
                    id,
                    target,
                    run: async () => write(store, id, target),
                  });
                }}
              >
                {lifecycleToggleLabel(boardState)}
              </button>
              <button
                type="button"
                data-testid={`remove-${id}`}
                onClick={() =>
                  setPending({
                    id,
                    target: REMOVED_LIFECYCLE_STATE,
                    run: async () => {
                      await lifecycleStore.removeBreakpoint(id);
                    },
                  })
                }
              >
                Remove
              </button>
            </div>
          );
        })}
      </div>
      {pending ? (
        <button type="button" data-testid="confirm" onClick={confirmPending}>
          Confirm {pending.target}
        </button>
      ) : null}
      {failed ? (
        <div data-testid="error" role="status">
          <span data-testid="error-message">{failed.message}</span>
          <button type="button" data-testid="retry" onClick={() => void failed.retry()}>
            Retry
          </button>
        </div>
      ) : null}
    </div>
  );
}

// ── the fixture ─────────────────────────────────────────────────────────

let container: HTMLDivElement;
let root: Root | undefined;

function render(ui: ReactElement) {
  act(() => {
    root = createRoot(container);
    root.render(ui);
  });
}

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
});

const byTestId = (id: string) => container.querySelector<HTMLElement>(`[data-testid="${id}"]`);
const cardIds = () =>
  [...container.querySelectorAll('[data-testid^="card-"]')].map((el) =>
    el.getAttribute("data-testid")!.replace("card-", ""),
  );
async function click(id: string) {
  await act(async () => {
    byTestId(id)!.click();
  });
}

/** Everything but the lifecycle field — what a transition may not touch. */
function payload(record: BreakpointRecordFields): string {
  const { lifecycle_state: _state, ...rest } = record as Record<string, unknown>;
  return JSON.stringify(rest);
}

describe("board filtering over lifecycle_state (FIE-022)", () => {
  it("lists only active records by default and never the removed one", () => {
    render(<Column store={db()} />);

    expect(cardIds()).toEqual(["BP-1"]);
    expect(byTestId("inbox-count")!.textContent).toBe("1");
  });

  it("adds obsolete records under the Show obsolete filter, still without the removed one", async () => {
    render(<Column store={db()} />);

    await click("toggle-filter");

    expect(cardIds()).toEqual(["BP-1", "BP-2"]);
    expect(byTestId("card-BP-2")!.className).toContain("bp-pipeline-card--muted");
    // The count is active-only, so a filter change does not move it.
    expect(byTestId("inbox-count")!.textContent).toBe("1");
  });

  it("keeps the removed record in storage with its capture intact", () => {
    const store = db();
    render(<Column store={store} />);

    expect(readLifecycleState(store.rows["BP-3"])).toBe("removed");
    expect(store.rows["BP-3"].transcript).toHaveLength(1);
    expect(store.rows["BP-3"].occurrence_count).toBe(3);
  });

  it("re-evaluates filter membership and the count on Mark obsolete, then on Restore", async () => {
    const store = db();
    const before = payload(store.rows["BP-1"]);
    render(<Column store={store} />);

    await click("toggle-BP-1");
    await click("confirm");

    // Out of the default filter, and the active-only count dropped by one.
    expect(cardIds()).toEqual([]);
    expect(byTestId("inbox-count")!.textContent).toBe("0");
    expect(readLifecycleState(store.rows["BP-1"])).toBe("obsolete");
    expect(payload(store.rows["BP-1"])).toBe(before);
    // Confirming wrote the lifecycle_state field exactly once — not twice,
    // not zero times, and no other field on the record moved (checked above).
    expect(store.writes).toBe(1);

    // …and it is in the filter that includes obsolete, muted, offering Restore.
    await click("toggle-filter");
    expect(cardIds()).toEqual(["BP-1", "BP-2"]);
    expect(byTestId("badge-BP-1")!.textContent).toBe("obsolete");
    expect(byTestId("toggle-BP-1")!.textContent).toBe("Restore");

    await click("toggle-BP-1");
    await click("confirm");

    expect(byTestId("badge-BP-1")!.textContent).toBe("active");
    expect(byTestId("inbox-count")!.textContent).toBe("1");
    expect(readLifecycleState(store.rows["BP-1"])).toBe("active");
    // Restore round-trips to the exact same payload Mark obsolete started
    // from — the write is idempotent in the sense that it never drifts.
    expect(payload(store.rows["BP-1"])).toBe(before);
    // The round trip is two single-field writes total, one per direction.
    expect(store.writes).toBe(2);
  });

  it("never changes the ?breakpoint=<id> deep link across a Mark obsolete / Restore round trip", async () => {
    const store = db();
    window.history.pushState(null, "", "/?view=pipeline&breakpoint=BP-1");
    try {
      render(<Column store={store} />);

      await click("toggle-BP-1");
      await click("confirm");
      expect(readLifecycleState(store.rows["BP-1"])).toBe("obsolete");
      // Unlike Remove (CON-011), the reversible toggle never clears or
      // otherwise touches the deep link: the breakpoint stays linkable.
      expect(window.location.search).toBe("?view=pipeline&breakpoint=BP-1");

      await click("toggle-filter");
      await click("toggle-BP-1");
      await click("confirm");
      expect(readLifecycleState(store.rows["BP-1"])).toBe("active");
      expect(window.location.search).toBe("?view=pipeline&breakpoint=BP-1");
    } finally {
      window.history.pushState(null, "", "/");
    }
  });

  it("drops a removed card from every lifecycle filter while retaining the record", async () => {
    const store = db();
    const before = payload(store.rows["BP-1"]);
    render(<Column store={store} />);

    await click("remove-BP-1");
    await click("confirm");

    expect(cardIds()).toEqual([]);
    expect(byTestId("inbox-count")!.textContent).toBe("0");

    await click("toggle-filter");
    expect(cardIds()).toEqual(["BP-2"]);

    // Detached, not deleted: the record is still there, unchanged but for the
    // one field.
    expect(readLifecycleState(store.rows["BP-1"])).toBe("removed");
    expect(payload(store.rows["BP-1"])).toBe(before);
  });
});

describe("the failure, rollback and retry path (FIE-022, CON-012/CON-016)", () => {
  it("rolls a failed Mark obsolete back and applies it on Retry", async () => {
    const store = db();
    const before = payload(store.rows["BP-1"]);
    render(<Column store={store} />);

    store.fail = true;
    await click("toggle-BP-1");
    await click("confirm");

    // Nothing moved: the card, its badge, the count and the record itself.
    expect(cardIds()).toEqual(["BP-1"]);
    expect(byTestId("badge-BP-1")!.textContent).toBe("active");
    expect(byTestId("inbox-count")!.textContent).toBe("1");
    expect(readLifecycleState(store.rows["BP-1"])).toBe("active");
    expect(payload(store.rows["BP-1"])).toBe(before);
    expect(byTestId("error")!.textContent).toContain("BP-1");
    expect(byTestId("retry")).not.toBeNull();
    // The confirmation is gone — Retry does not ask again.
    expect(byTestId("confirm")).toBeNull();

    store.fail = false;
    await click("retry");

    expect(store.writes).toBe(2);
    expect(byTestId("confirm")).toBeNull();
    expect(byTestId("error")).toBeNull();
    expect(readLifecycleState(store.rows["BP-1"])).toBe("obsolete");
    expect(payload(store.rows["BP-1"])).toBe(before);
    expect(cardIds()).toEqual([]);
    expect(byTestId("inbox-count")!.textContent).toBe("0");
  });

  it("rolls a failed Remove back and applies it on Retry", async () => {
    const store = db();
    const before = payload(store.rows["BP-1"]);
    render(<Column store={store} />);

    store.fail = true;
    await click("remove-BP-1");
    await click("confirm");

    expect(cardIds()).toEqual(["BP-1"]);
    expect(byTestId("inbox-count")!.textContent).toBe("1");
    expect(readLifecycleState(store.rows["BP-1"])).toBe("active");
    expect(byTestId("error")!.textContent).toContain("BP-1");

    store.fail = false;
    await click("retry");

    expect(byTestId("error")).toBeNull();
    expect(cardIds()).toEqual([]);
    expect(readLifecycleState(store.rows["BP-1"])).toBe("removed");
    expect(payload(store.rows["BP-1"])).toBe(before);
  });

  it("retries a removal that had in fact landed, idempotently", async () => {
    const store = db();
    const lifecycleStore = createBreakpointLifecycleStore(client(store));
    const before = payload(store.rows["BP-3"]);

    // BP-3 is already `removed`: the write a retry re-issues is a no-op that
    // still reports success, so a retry after an unclear failure is safe.
    await expect(lifecycleStore.removeBreakpoint("BP-3")).resolves.toMatchObject({
      id: "BP-3",
      lifecycleState: "removed",
      previous: "removed",
      changed: false,
    });
    expect(readLifecycleState(store.rows["BP-3"])).toBe("removed");
    expect(payload(store.rows["BP-3"])).toBe(before);

    // …and the board still does not list it, in either filter.
    render(<Column store={store} />);
    expect(cardIds()).toEqual(["BP-1"]);
    await click("toggle-filter");
    expect(cardIds()).toEqual(["BP-1", "BP-2"]);
  });
});
