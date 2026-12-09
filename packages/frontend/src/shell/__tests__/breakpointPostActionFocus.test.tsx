// @vitest-environment jsdom
/**
 * The Breakpoints Column's post-action focus handoff, over a column harness
 * that runs BOTH lifecycle paths through the one shared helper: the
 * reversible "Mark obsolete"/"Restore" (CON-005) and the confirmed removal
 * (CON-006), each completing on a card that then leaves the list.
 *
 * @implements CON-002 — "After any completed action the menu closes and focus
 * moves to the trigger of the next remaining card, or to the column header
 * when no card remains." Both halves are pinned here: the acting card's menu
 * is closed after a completed action (and NOT after a mere activation, which
 * only opens the confirmation), and focus lands on the card that took its
 * place — including when the acting card was never in the list to begin with
 * (an obsolete one acted on while "Show obsolete" is off), and including when
 * a removal's confirmation would otherwise hand focus back to a menu item
 * that has just unmounted.
 *
 * The column is a minimal harness, not the Pipeline view: what is under test
 * is the contract every board renders its lifecycle actions from.
 */
import { act, useCallback, useMemo, useRef, useState, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { BreakpointCardMenu } from "@/components/breakpoints/BreakpointCardMenu";
import { RemoveBreakpointDialog } from "@/components/breakpoints/RemoveBreakpointDialog";
import {
  applyBreakpointFocusHandoff,
  planBreakpointFocusHandoff,
  resolveBreakpointFocusTarget,
  useBreakpointPostActionFocus,
} from "@/shell/breakpointPostActionFocus";
import type { BreakpointLifecycleState, BreakpointSummary } from "@/shell/breakpointRemoval";
import type { ObsoleteToggleRequest } from "@/shell/breakpointObsoleteToggle";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

// ── the pure half ───────────────────────────────────────────────────────

describe("resolving where focus goes (CON-002)", () => {
  const listed = ["BP-1", "BP-2", "BP-3"];

  it("gives the vacated position to the card that took it", () => {
    const plan = planBreakpointFocusHandoff("BP-2", listed);
    expect(resolveBreakpointFocusTarget(plan, ["BP-1", "BP-3"])).toEqual({ kind: "card", breakpointId: "BP-3" });
  });

  it("falls back to the remaining neighbour when the last card went", () => {
    const plan = planBreakpointFocusHandoff("BP-3", listed);
    expect(resolveBreakpointFocusTarget(plan, ["BP-1", "BP-2"])).toEqual({ kind: "card", breakpointId: "BP-2" });
  });

  it("keeps the acting card's own trigger when the action left it listed", () => {
    const plan = planBreakpointFocusHandoff("BP-2", listed);
    expect(resolveBreakpointFocusTarget(plan, listed)).toEqual({ kind: "card", breakpointId: "BP-2" });
  });

  it("goes to the column header when no card remains", () => {
    const plan = planBreakpointFocusHandoff("BP-1", ["BP-1"]);
    expect(resolveBreakpointFocusTarget(plan, [])).toEqual({ kind: "column-header" });
  });

  it("takes the first remaining card for an acting card that was filtered out", () => {
    // Not in the list at all: there is no position to inherit, but focus
    // still has to land in the column.
    const plan = planBreakpointFocusHandoff("BP-9", listed);
    expect(plan.index).toBe(-1);
    expect(resolveBreakpointFocusTarget(plan, listed)).toEqual({ kind: "card", breakpointId: "BP-1" });
    expect(resolveBreakpointFocusTarget(plan, [])).toEqual({ kind: "column-header" });
  });
});

// ── the column harness ──────────────────────────────────────────────────

interface Row {
  id: string;
  title: string;
  lifecycleState: BreakpointLifecycleState;
}

const ROWS: Row[] = [
  { id: "BP-1", title: "Checkout total is wrong", lifecycleState: "active" },
  { id: "BP-2", title: "Stale price badge", lifecycleState: "active" },
  { id: "BP-3", title: "Tooltip never closes", lifecycleState: "active" },
];

/**
 * A Breakpoints Column: the "Show obsolete" filter (WID-019, default off),
 * a card per listed breakpoint with the real card menu, and the real removal
 * confirmation. Both action paths report their completed write through the
 * one `actionCompleted` the shared helper gives them.
 */
function Column({ rows: initialRows = ROWS }: { rows?: Row[] }): ReactElement {
  const [rows, setRows] = useState(initialRows);
  const [showObsolete, setShowObsolete] = useState(false);
  const [pending, setPending] = useState<{ breakpoint: BreakpointSummary; trigger: HTMLElement } | null>(null);
  const column = useRef<HTMLDivElement | null>(null);

  const listed = useMemo(
    () => rows.filter((row) => row.lifecycleState === "active" || showObsolete),
    [rows, showObsolete],
  );
  const listedIds = useMemo(() => listed.map((row) => row.id), [listed]);
  const { completedAction, actionCompleted } = useBreakpointPostActionFocus(listedIds, column);

  /** The reversible path (CON-005), completed: the write landed, so the
   * board's own state follows it — and the focus plan is taken first, while
   * the acting card is still listed. */
  const onObsoleteToggle = useCallback(
    (request: ObsoleteToggleRequest) => {
      actionCompleted(request.breakpointId, "lifecycle-toggle");
      setRows((current) =>
        current.map((row) =>
          row.id === request.breakpointId ? { ...row, lifecycleState: request.targetState } : row,
        ),
      );
    },
    [actionCompleted],
  );

  /** The destructive path (CON-006), completed: same two steps, after the
   * confirmation. */
  const confirmRemoval = useCallback(() => {
    if (!pending) return;
    const { id } = pending.breakpoint;
    setPending(null);
    actionCompleted(id, "remove");
    setRows((current) => current.filter((row) => row.id !== id));
  }, [pending, actionCompleted]);

  return (
    <div className="pipeline-column" ref={column}>
      <div className="pipeline-column-header" data-testid="column-header">
        Breakpoints
        <button type="button" data-testid="toggle-filter" onClick={() => setShowObsolete((on) => !on)}>
          {showObsolete ? "Hide obsolete" : "Show obsolete"}
        </button>
      </div>
      <div className="pipeline-column-body">
        {listed.map((row) => (
          <div key={row.id} className="bp-pipeline-card" data-testid={`card-${row.id}`}>
            <span>{row.title}</span>
            <BreakpointCardMenu
              breakpoint={row}
              completedAction={completedAction}
              onObsoleteToggle={onObsoleteToggle}
              onRemove={(breakpoint, trigger) => setPending({ breakpoint, trigger })}
            />
          </div>
        ))}
      </div>
      {/* The inspector's surface for a breakpoint the filter hides — the
          case with no card, and therefore no position, to inherit. */}
      {rows
        .filter((row) => !listedIds.includes(row.id))
        .map((row) => (
          <button
            key={row.id}
            type="button"
            data-testid={`inspector-toggle-${row.id}`}
            onClick={() =>
              onObsoleteToggle({
                breakpointId: row.id,
                currentState: row.lifecycleState,
                targetState: row.lifecycleState === "active" ? "obsolete" : "active",
                surface: "inspector",
                trigger: null,
              })
            }
          >
            Restore {row.id}
          </button>
        ))}
      {pending ? (
        <RemoveBreakpointDialog
          breakpoint={pending.breakpoint}
          returnFocusTo={pending.trigger}
          onConfirm={confirmRemoval}
          onCancel={() => setPending(null)}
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
const triggerOf = (id: string) =>
  container.querySelector<HTMLElement>(`.bp-card-menu-trigger[data-breakpoint-id="${id}"]`)!;
const openMenu = async (id: string) => {
  await act(async () => {
    triggerOf(id).click();
  });
};
const clickMenuItem = async (id: string, action: "lifecycle-toggle" | "remove") => {
  await act(async () => {
    container
      .querySelector<HTMLElement>(`[data-breakpoint-id="${id}"] [data-testid="bp-card-menu-${action}"]`)!
      .click();
  });
};
const cardIds = () =>
  [...container.querySelectorAll("[data-testid^='card-']")].map((card) =>
    card.getAttribute("data-testid")!.replace("card-", ""),
  );

describe("post-action focus in the Breakpoints Column (CON-002)", () => {
  it("hands focus to the next remaining card after a completed Mark obsolete", async () => {
    render(<Column />);
    await openMenu("BP-2");
    expect(container.querySelector('[role="menu"]')).not.toBeNull();

    await clickMenuItem("BP-2", "lifecycle-toggle");

    // The card left the default filter view, so its kebab went with it.
    expect(cardIds()).toEqual(["BP-1", "BP-3"]);
    expect(document.activeElement).toBe(triggerOf("BP-3"));
    expect(container.querySelector('[role="menu"]')).toBeNull();
  });

  it("keeps the acting card's own trigger, menu closed, when the action left it listed", async () => {
    render(<Column />);
    await act(async () => {
      byTestId("toggle-filter")!.click();
    });
    await openMenu("BP-2");

    await clickMenuItem("BP-2", "lifecycle-toggle");

    expect(cardIds()).toEqual(["BP-1", "BP-2", "BP-3"]);
    expect(document.activeElement).toBe(triggerOf("BP-2"));
    expect(container.querySelector('[role="menu"]')).toBeNull();
  });

  it("hands focus on after a confirmed removal, over the dialog's own focus restore", async () => {
    render(<Column />);
    await openMenu("BP-1");

    await clickMenuItem("BP-1", "remove");
    // A single activation only opens the confirmation: nothing has completed
    // yet, so the menu is still open behind it.
    expect(byTestId("bp-remove-dialog")).not.toBeNull();
    expect(container.querySelector('[role="menu"]')).not.toBeNull();

    await act(async () => {
      byTestId("bp-remove-confirm")!.click();
    });

    expect(cardIds()).toEqual(["BP-2", "BP-3"]);
    // The dialog would return focus to the menu item it was opened from,
    // which unmounted with the card; the column's handoff is what decides.
    expect(document.activeElement).toBe(triggerOf("BP-2"));
  });

  it("falls back to the column header when the last card goes", async () => {
    render(<Column rows={[ROWS[0]]} />);
    await openMenu("BP-1");

    await clickMenuItem("BP-1", "remove");
    await act(async () => {
      byTestId("bp-remove-confirm")!.click();
    });

    expect(cardIds()).toEqual([]);
    expect(document.activeElement).toBe(byTestId("column-header"));
    // Focusable for this handoff only — never a stop in the tab order.
    expect(byTestId("column-header")!.getAttribute("tabindex")).toBe("-1");
  });

  it("hands focus into the column for a card that was filtered out of the list", async () => {
    render(<Column rows={[{ ...ROWS[0], lifecycleState: "obsolete" }, ROWS[1], ROWS[2]]} />);
    // BP-1 is obsolete and "Show obsolete" is off: it has no card, so there
    // is no position to inherit — the action can only come from elsewhere.
    expect(cardIds()).toEqual(["BP-2", "BP-3"]);

    await act(async () => {
      byTestId("inspector-toggle-BP-1")!.click();
    });

    expect(cardIds()).toEqual(["BP-1", "BP-2", "BP-3"]);
    expect(document.activeElement).toBe(triggerOf("BP-1"));
  });

  it("does nothing without a card, a header or a plan", () => {
    const empty = document.createElement("div");
    expect(applyBreakpointFocusHandoff(null, empty)).toBeNull();
    expect(applyBreakpointFocusHandoff(planBreakpointFocusHandoff("BP-1", ["BP-1"]), empty)).toBeNull();
  });
});
