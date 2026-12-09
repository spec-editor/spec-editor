// @vitest-environment jsdom
/**
 * Integration test for CON-012's failure handling end to end, with the REAL
 * UI wired together: `BreakpointCardMenu` (CON-002), `BreakpointInspectorActions`
 * (CON-003), `RemoveBreakpointDialog` (CON-006) and `RemoveBreakpointError` —
 * the non-blocking error CON-012 itself renders — all driven through the real
 * confirm/retry/dismiss flow (`shell/breakpointRemoval.ts`'s `createRemoveFlow`)
 * and the real single-field write (`shell/breakpointLifecycleState.ts`), over a
 * fake MCP client that can be told to fail like a storage error, a dropped
 * network call, or a call whose write landed before the response was lost.
 *
 * No other test renders `RemoveBreakpointError` itself, or drives a failure
 * from BOTH entry points against a board that tracks its own inbox count and
 * the header Breakpoint button badge (WID-022) alongside the card.
 *
 * @implements CON-012 — full board/count/badge rollback on a failed write, a
 * non-blocking error naming the breakpoint with a Retry affordance, no
 * re-opened confirmation on Retry, an idempotent Retry (both against a write
 * that never landed and against one that landed but whose response was
 * lost), focus restored to the invoking trigger (card menu item or inspector
 * button) with the trigger left operable, and a dismissal that issues no
 * further write and leaves the pre-removal state in place — from both the
 * card menu and the Breakpoint Inspector.
 */
import { act, useMemo, useRef, useState, useSyncExternalStore, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { BreakpointCardMenu } from "../BreakpointCardMenu";
import { BreakpointInspectorActions } from "../BreakpointInspectorActions";
import { RemoveBreakpointDialog } from "../RemoveBreakpointDialog";
import { RemoveBreakpointError } from "../RemoveBreakpointError";
import {
  ACTIVE_LIFECYCLE_STATE,
  REMOVED_LIFECYCLE_STATE,
  createBreakpointLifecycleStore,
  readLifecycleState,
  validateTransition,
  writeLifecycleState,
  type BreakpointLifecycleClient,
  type BreakpointRecordFields,
} from "@/shell/breakpointLifecycleState";
import { createRemoveFlow, type BreakpointSummary } from "@/shell/breakpointRemoval";
import type { ObsoleteToggleHandler } from "@/shell/breakpointObsoleteToggle";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

// ── the fake storage and transport ─────────────────────────────────────────

type FailureMode = "none" | "storage" | "network" | "landed-then-drop";

interface Db {
  rows: Record<string, BreakpointRecordFields>;
  fail: FailureMode;
  calls: number;
}

function row(id: string, title: string): BreakpointRecordFields {
  return {
    id,
    title,
    transcript: [{ id: `${id}-t1`, author: "owner", text: "the total ignores the discount" }],
    occurrence_count: 3,
    captured_at: "2026-09-01T10:00:00Z",
    lifecycle_state: ACTIVE_LIFECYCLE_STATE,
  };
}

function db(): Db {
  return { rows: { "BP-1": row("BP-1", "Checkout total is wrong") }, fail: "none", calls: 0 };
}

/** The MCP transport `createBreakpointLifecycleStore` removes through, with
 * every failure CON-012 has to survive: a refused/failed storage write
 * reported in the payload, a dropped call that throws, and a call that threw
 * AFTER the write had in fact landed — the case Retry's idempotency exists
 * for. */
function client(store: Db): BreakpointLifecycleClient {
  const callToolJson = async (_tool: string, args: Record<string, unknown>) => {
    store.calls += 1;
    const id = String(args.id);
    if (store.fail === "network") {
      throw new Error("connection lost");
    }
    if (store.fail === "storage") {
      return { error: "disk full", error_kind: "storage", retryable: true };
    }
    const landedThenDropped = store.fail === "landed-then-drop" && store.calls === 1;
    const previous = readLifecycleState(store.rows[id]);
    store.rows[id] = writeLifecycleState(store.rows[id], validateTransition(previous, REMOVED_LIFECYCLE_STATE));
    if (landedThenDropped) throw new Error("connection lost");
    return { id, lifecycle: REMOVED_LIFECYCLE_STATE, previous, changed: previous !== REMOVED_LIFECYCLE_STATE };
  };
  return { callToolJson } as unknown as BreakpointLifecycleClient;
}

// ── the harness: a board of one card, its inbox count and WID-022's badge ──

function Board({ store, breakpointId, title }: { store: Db; breakpointId: string; title: string }): ReactElement {
  // The board's own idea of what is on screen: it moves ONLY once the flow
  // confirms the outcome (`onRemoved`), never by re-reading storage on every
  // render — which is what makes the CON-012 rollback claim ("board state is
  // left exactly as before") meaningful even for a write that landed on the
  // server before its response was lost (see the "landed-then-drop" cases
  // below): the record is already `removed` underneath, but the board has
  // not been told that yet, so it must still show the card.
  const [onBoard, setOnBoard] = useState(true);
  const lifecycleStore = useMemo(() => createBreakpointLifecycleStore(client(store)), [store]);
  const trigger = useRef<HTMLElement | null>(null);

  const flow = useMemo(
    () =>
      createRemoveFlow({
        persistRemoval: async (breakpoint) => {
          await lifecycleStore.removeBreakpoint(breakpoint.id);
        },
        onRemoved: () => setOnBoard(false),
        onRemovalFailed: () => {},
      }),
    [lifecycleStore],
  );
  const state = useSyncExternalStore(flow.subscribe, flow.getState, flow.getState);

  const activeCount = onBoard ? 1 : 0;
  const summary: BreakpointSummary = { id: breakpointId, title, lifecycleState: "active" };
  const noopToggle: ObsoleteToggleHandler = () => {};

  function requestRemoval(breakpoint: BreakpointSummary, source: "card-menu" | "inspector", el: HTMLElement) {
    trigger.current = el;
    flow.requestRemoval(breakpoint, source);
  }

  return (
    <div>
      <span data-testid="inbox-count">{activeCount}</span>
      <span data-testid="wid-022-badge">{activeCount}</span>
      {onBoard ? (
        <div data-testid={`card-${breakpointId}`} className="bp-pipeline-card">
          <span data-testid="lifecycle-badge">active</span>
          <BreakpointCardMenu
            breakpoint={summary}
            onObsoleteToggle={noopToggle}
            onRemove={(bp, el) => requestRemoval(bp, "card-menu", el)}
            busy={state.busy}
          />
        </div>
      ) : null}
      <BreakpointInspectorActions
        breakpoint={summary}
        onObsoleteToggle={noopToggle}
        onRemove={(bp, el) => requestRemoval(bp, "inspector", el)}
        busy={state.busy}
      />
      {state.pending ? (
        <RemoveBreakpointDialog
          breakpoint={state.pending.breakpoint}
          busy={state.busy}
          returnFocusTo={trigger.current}
          onConfirm={() => void flow.confirm()}
          onCancel={flow.cancel}
        />
      ) : null}
      {state.failed ? (
        <RemoveBreakpointError
          breakpoint={state.failed.request.breakpoint}
          failure={state.failed}
          busy={state.busy}
          onRetry={() => void flow.retry()}
          onDismiss={flow.dismissError}
        />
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
async function click(id: string) {
  await act(async () => {
    byTestId(id)!.click();
  });
}

const TITLE = "Checkout total is wrong";

describe("breakpoint removal failure handling, end to end (CON-012)", () => {
  const SOURCES = ["card-menu", "inspector"] as const;

  for (const source of SOURCES) {
    const triggerId = source === "card-menu" ? "bp-card-menu-remove" : "bp-inspector-remove";

    async function openAndConfirm() {
      if (source === "card-menu") await click("bp-card-menu-trigger");
      await click(triggerId);
      await click("bp-remove-confirm");
    }

    for (const failMode of ["storage", "network"] as const) {
      it(`rolls the board back and shows a retryable error naming the breakpoint on a ${failMode} failure from the ${source}`, async () => {
        const store = db();
        store.fail = failMode;
        render(<Board store={store} breakpointId="BP-1" title={TITLE} />);

        await openAndConfirm();

        // Full rollback: the card, its badge, the inbox count and WID-022's
        // badge are exactly as before — any optimistic removal is undone.
        expect(byTestId("card-BP-1")).not.toBeNull();
        expect(byTestId("lifecycle-badge")!.textContent).toBe("active");
        expect(byTestId("inbox-count")!.textContent).toBe("1");
        expect(byTestId("wid-022-badge")!.textContent).toBe("1");
        expect(readLifecycleState(store.rows["BP-1"])).toBe("active");
        // No confirmation is left open or re-opened.
        expect(byTestId("bp-remove-dialog")).toBeNull();
        // A non-blocking error naming the breakpoint, with Retry.
        const error = byTestId("bp-remove-error");
        expect(error).not.toBeNull();
        expect(error!.getAttribute("role")).toBe("status");
        expect(byTestId("bp-remove-error-message")!.textContent).toContain(TITLE);
        expect(byTestId("bp-remove-error-retry")).not.toBeNull();
        // Focus is back on the trigger that invoked the action, and it works.
        const triggerEl = byTestId(triggerId)!;
        expect(document.activeElement).toBe(triggerEl);
        expect((triggerEl as HTMLButtonElement).disabled).toBe(false);
      });
    }

    it(`retries the exact same write with no re-opened confirmation and applies the removal outcome, from the ${source}`, async () => {
      const store = db();
      store.fail = "storage";
      render(<Board store={store} breakpointId="BP-1" title={TITLE} />);
      await openAndConfirm();
      expect(store.calls).toBe(1);

      store.fail = "none";
      await click("bp-remove-error-retry");

      expect(byTestId("bp-remove-dialog")).toBeNull();
      expect(byTestId("bp-remove-error")).toBeNull();
      expect(byTestId("card-BP-1")).toBeNull();
      expect(byTestId("inbox-count")!.textContent).toBe("0");
      expect(byTestId("wid-022-badge")!.textContent).toBe("0");
      expect(readLifecycleState(store.rows["BP-1"])).toBe("removed");
      expect(store.calls).toBe(2);
    });

    it(`retry is idempotent when the write had in fact landed before the response was lost, from the ${source}`, async () => {
      const store = db();
      store.fail = "landed-then-drop";
      render(<Board store={store} breakpointId="BP-1" title={TITLE} />);

      await openAndConfirm();

      // The write landed, but the UI only knows the call failed: the board
      // still shows the rolled-back state and the retryable error...
      expect(byTestId("card-BP-1")).not.toBeNull();
      expect(byTestId("bp-remove-error")).not.toBeNull();
      // ...even though the record itself is already removed underneath it.
      expect(readLifecycleState(store.rows["BP-1"])).toBe("removed");

      await click("bp-remove-error-retry");

      // The retried write is the accepted removed->removed no-op, treated as
      // success: no re-opened confirmation, and the removal outcome applies.
      expect(byTestId("bp-remove-dialog")).toBeNull();
      expect(byTestId("bp-remove-error")).toBeNull();
      expect(byTestId("card-BP-1")).toBeNull();
      expect(byTestId("inbox-count")!.textContent).toBe("0");
      expect(byTestId("wid-022-badge")!.textContent).toBe("0");
      expect(store.calls).toBe(2);
    });

    it(`dismissing the error issues no further write and leaves the breakpoint and trigger untouched, from the ${source}`, async () => {
      const store = db();
      store.fail = "network";
      render(<Board store={store} breakpointId="BP-1" title={TITLE} />);
      await openAndConfirm();
      const callsAfterFailure = store.calls;

      await click("bp-remove-error-dismiss");

      expect(store.calls).toBe(callsAfterFailure);
      expect(byTestId("bp-remove-error")).toBeNull();
      expect(byTestId("bp-remove-dialog")).toBeNull();
      expect(byTestId("card-BP-1")).not.toBeNull();
      expect(byTestId("inbox-count")!.textContent).toBe("1");
      expect(readLifecycleState(store.rows["BP-1"])).toBe("active");
      // The trigger is still operable: a fresh activation opens the
      // confirmation again, from the same node the error was dismissed on.
      const triggerEl = byTestId(triggerId)!;
      expect((triggerEl as HTMLButtonElement).disabled).toBe(false);
      expect(document.activeElement).toBe(triggerEl);
      await click(triggerId);
      expect(byTestId("bp-remove-dialog")).not.toBeNull();
    });
  }
});
