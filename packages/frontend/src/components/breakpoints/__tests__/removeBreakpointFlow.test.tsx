// @vitest-environment jsdom
/**
 * Integration test for the breakpoint "Remove" flow end to end: the card
 * menu (CON-002) and the Breakpoint Inspector (CON-003) rendered from the
 * shared action model, wired through `createRemoveFlow` into the
 * confirmation dialog.
 *
 * @implements CON-006 — it pins that the whole flow is implementable from
 * the shell's contract alone: Remove is the last, separated, destructive
 * entry in both places for either lifecycle state, one activation only
 * opens the dialog, Escape/Cancel close it leaving the board untouched and
 * focus on the invoking trigger, and a confirmation delegates to the
 * removal-outcome (CON-011) or failure-handling (CON-012) callback — never
 * neither, never both.
 *
 * The board here is a minimal harness, not the Pipeline view: what is
 * under test is the contract every Pipeline board renders from, which is
 * what this tree owns.
 */
import { act, useMemo, useRef, useState, useSyncExternalStore, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RemoveBreakpointDialog } from "../RemoveBreakpointDialog";
import {
  MENU_SEPARATOR_CLASS,
  breakpointCardMenuActions,
  breakpointInspectorActions,
  createRemoveFlow,
  type BreakpointLifecycleState,
  type BreakpointSummary,
  type RemoveFlowHandlers,
} from "@/shell/breakpointRemoval";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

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

const BREAKPOINT: Omit<BreakpointSummary, "lifecycleState"> = {
  id: "BP-7",
  title: "Checkout total is wrong",
};

/** A breakpoint card with its lifecycle menu plus the inspector's
 * secondary actions — both built from the shared action model, both
 * driving the same flow. */
function Board({
  lifecycleState,
  handlers,
  onToggleRequested,
}: {
  lifecycleState: BreakpointLifecycleState;
  handlers: RemoveFlowHandlers;
  onToggleRequested?: () => void;
}) {
  const breakpoint: BreakpointSummary = { ...BREAKPOINT, lifecycleState };
  const [onBoard, setOnBoard] = useState(true);
  const trigger = useRef<HTMLElement | null>(null);

  const flow = useMemo(
    () =>
      createRemoveFlow({
        persistRemoval: handlers.persistRemoval,
        onRemoved: (request) => {
          // CON-011's outcome, as far as this harness models it: the card
          // leaves the board.
          setOnBoard(false);
          handlers.onRemoved(request);
        },
        onRemovalFailed: handlers.onRemovalFailed,
      }),
    [handlers],
  );
  const state = useSyncExternalStore(flow.subscribe, flow.getState, flow.getState);

  function activate(action: { id: string }, source: "card-menu" | "inspector", el: HTMLElement) {
    if (action.id === "remove") {
      trigger.current = el;
      flow.requestRemoval(breakpoint, source);
    } else {
      onToggleRequested?.();
    }
  }

  return (
    <div>
      {onBoard ? (
        <div className="bp-pipeline-card" data-testid="card">
          <span data-testid="lifecycle-badge">{breakpoint.lifecycleState}</span>
          <div role="menu" aria-label="Breakpoint actions" data-testid="card-menu" className="bp-card-menu-list">
            {breakpointCardMenuActions(breakpoint).map((action) => (
              <div key={action.id} style={{ display: "contents" }}>
                {action.separatorAbove ? <div className={MENU_SEPARATOR_CLASS} role="separator" /> : null}
                <button
                  type="button"
                  role="menuitem"
                  className={action.className}
                  data-testid={`card-menu-${action.id}`}
                  onClick={(e) => activate(action, "card-menu", e.currentTarget)}
                >
                  {action.label}
                </button>
              </div>
            ))}
          </div>
          <div className="bp-inspector-actions" data-testid="inspector-actions">
            {breakpointInspectorActions(breakpoint).map((action) => (
              <button
                key={action.id}
                type="button"
                className={action.className}
                data-testid={`inspector-${action.id}`}
                onClick={(e) => activate(action, "inspector", e.currentTarget)}
              >
                {action.label}
              </button>
            ))}
          </div>
        </div>
      ) : (
        <div className="bp-removed-banner" data-testid="removed-banner">
          Removed
        </div>
      )}
      {state.pending ? (
        <RemoveBreakpointDialog
          breakpoint={state.pending.breakpoint}
          busy={state.busy}
          returnFocusTo={trigger.current}
          onConfirm={() => void flow.confirm()}
          onCancel={flow.cancel}
        />
      ) : null}
    </div>
  );
}

function spyHandlers(persistRemoval: RemoveFlowHandlers["persistRemoval"] = vi.fn()) {
  return {
    persistRemoval: vi.fn(persistRemoval),
    onRemoved: vi.fn(),
    onRemovalFailed: vi.fn(),
  };
}

const dialog = () => container.querySelector('[data-testid="bp-remove-dialog"]');
const cancelButton = () => container.querySelector<HTMLButtonElement>('[data-testid="bp-remove-cancel"]')!;
const confirmButton = () => container.querySelector<HTMLButtonElement>('[data-testid="bp-remove-confirm"]')!;
const byTestId = (id: string) => container.querySelector<HTMLButtonElement>(`[data-testid="${id}"]`)!;

const STATES: BreakpointLifecycleState[] = ["active", "obsolete"];

describe("breakpoint Remove flow", () => {
  for (const state of STATES) {
    it(`renders Remove last, behind a separator and in danger styling, in both places (${state})`, () => {
      render(<Board lifecycleState={state} handlers={spyHandlers()} />);

      const items = [...container.querySelectorAll('[role="menuitem"]')];
      expect(items.map((i) => i.textContent)).toEqual([state === "active" ? "Mark obsolete" : "Restore", "Remove"]);

      const remove = byTestId("card-menu-remove");
      expect(items[items.length - 1]).toBe(remove);
      expect(remove.className.split(" ")).toContain("bp-card-menu-item--danger");
      expect(container.querySelector(`.${MENU_SEPARATOR_CLASS}`)).not.toBeNull();
      // The divider sits between the reversible entry and Remove.
      const menu = byTestId("card-menu");
      const flattened = [...menu.querySelectorAll(`[role="menuitem"], .${MENU_SEPARATOR_CLASS}`)];
      expect(flattened[flattened.length - 2]?.className).toContain(MENU_SEPARATOR_CLASS);

      const inspectorButtons = [...byTestId("inspector-actions").querySelectorAll("button")];
      expect(inspectorButtons.map((b) => b.textContent)).toEqual([
        state === "active" ? "Mark obsolete" : "Restore",
        "Remove",
      ]);
      expect(inspectorButtons[inspectorButtons.length - 1]).toBe(byTestId("inspector-remove"));
      expect(byTestId("inspector-remove").className.split(" ")).toContain("toolbar-btn-danger");
    });

    for (const source of ["card-menu", "inspector"] as const) {
      const triggerId = source === "card-menu" ? "card-menu-remove" : "inspector-remove";

      it(`opens the confirmation without touching the board on a single activation from the ${source} (${state})`, async () => {
        const handlers = spyHandlers();
        render(<Board lifecycleState={state} handlers={handlers} />);

        await act(async () => {
          byTestId(triggerId).click();
        });

        expect(dialog()).not.toBeNull();
        expect(container.textContent).toContain("Checkout total is wrong");
        expect(container.textContent).toContain("cannot be undone");
        expect(handlers.persistRemoval).not.toHaveBeenCalled();
        expect(handlers.onRemoved).not.toHaveBeenCalled();
        expect(handlers.onRemovalFailed).not.toHaveBeenCalled();
        expect(byTestId("card")).not.toBeNull();
        expect(byTestId("lifecycle-badge").textContent).toBe(state);
        expect(document.activeElement).toBe(cancelButton());
      });

      it(`Escape closes the confirmation, changes nothing and returns focus to the ${source} trigger (${state})`, async () => {
        const handlers = spyHandlers();
        render(<Board lifecycleState={state} handlers={handlers} />);

        await act(async () => {
          byTestId(triggerId).click();
        });
        await act(async () => {
          window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
        });

        expect(dialog()).toBeNull();
        expect(handlers.persistRemoval).not.toHaveBeenCalled();
        expect(handlers.onRemoved).not.toHaveBeenCalled();
        expect(handlers.onRemovalFailed).not.toHaveBeenCalled();
        expect(byTestId("lifecycle-badge").textContent).toBe(state);
        expect(document.activeElement).toBe(byTestId(triggerId));
      });

      it(`Cancel closes the confirmation, changes nothing and returns focus to the ${source} trigger (${state})`, async () => {
        const handlers = spyHandlers();
        render(<Board lifecycleState={state} handlers={handlers} />);

        await act(async () => {
          byTestId(triggerId).click();
        });
        await act(async () => {
          cancelButton().click();
        });

        expect(dialog()).toBeNull();
        expect(handlers.persistRemoval).not.toHaveBeenCalled();
        expect(handlers.onRemoved).not.toHaveBeenCalled();
        expect(handlers.onRemovalFailed).not.toHaveBeenCalled();
        expect(byTestId("card")).not.toBeNull();
        expect(document.activeElement).toBe(byTestId(triggerId));
      });

      it(`confirming delegates to the removal-outcome handler from the ${source} (${state})`, async () => {
        const handlers = spyHandlers(async () => {});
        render(<Board lifecycleState={state} handlers={handlers} />);

        await act(async () => {
          byTestId(triggerId).click();
        });
        const trigger = byTestId(triggerId);
        await act(async () => {
          confirmButton().click();
        });

        expect(handlers.persistRemoval).toHaveBeenCalledTimes(1);
        expect(handlers.persistRemoval).toHaveBeenCalledWith({ ...BREAKPOINT, lifecycleState: state });
        expect(handlers.onRemoved).toHaveBeenCalledTimes(1);
        expect(handlers.onRemoved).toHaveBeenCalledWith({
          breakpoint: { ...BREAKPOINT, lifecycleState: state },
          trigger: source,
        });
        expect(handlers.onRemovalFailed).not.toHaveBeenCalled();
        expect(dialog()).toBeNull();
        // The outcome handler owns what the board does next; the trigger
        // it was invoked from is gone with the card, so focus lands on the
        // element the harness left behind rather than on a stale node.
        expect(trigger.isConnected).toBe(false);
        expect(container.querySelector('[data-testid="removed-banner"]')).not.toBeNull();
      });

      it(`a failed write delegates to the failure handler and leaves the board untouched from the ${source} (${state})`, async () => {
        const error = new Error("storage unavailable");
        const handlers = spyHandlers(async () => {
          throw error;
        });
        render(<Board lifecycleState={state} handlers={handlers} />);

        await act(async () => {
          byTestId(triggerId).click();
        });
        await act(async () => {
          confirmButton().click();
        });

        expect(handlers.onRemovalFailed).toHaveBeenCalledTimes(1);
        expect(handlers.onRemovalFailed).toHaveBeenCalledWith(
          { breakpoint: { ...BREAKPOINT, lifecycleState: state }, trigger: source },
          error,
        );
        expect(handlers.onRemoved).not.toHaveBeenCalled();
        expect(dialog()).toBeNull();
        expect(byTestId("card")).not.toBeNull();
        expect(byTestId("lifecycle-badge").textContent).toBe(state);
        // CON-012: the trigger is back in focus and operable.
        expect(document.activeElement).toBe(byTestId(triggerId));
        expect(byTestId(triggerId).disabled).toBe(false);
      });
    }
  }

  it("leaves the reversible entry to its own action — Remove is the only one that confirms here", async () => {
    const handlers = spyHandlers();
    const onToggleRequested = vi.fn();
    render(<Board lifecycleState="active" handlers={handlers} onToggleRequested={onToggleRequested} />);

    await act(async () => {
      byTestId("card-menu-lifecycle-toggle").click();
    });

    expect(onToggleRequested).toHaveBeenCalledTimes(1);
    expect(dialog()).toBeNull();
    expect(handlers.persistRemoval).not.toHaveBeenCalled();
  });
});
