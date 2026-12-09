// @vitest-environment jsdom
/**
 * The obsolete-toggle trigger, on both of its surfaces: the breakpoint card
 * menu (CON-002) and the Breakpoint Inspector's secondary actions (CON-003).
 *
 * @implements CON-005 — what this pins is the trigger half of the action:
 * the entry is FIRST in the card menu and present as a secondary action in
 * the inspector, both labels come from the one resolver and therefore flip
 * with `lifecycle_state` on a re-render (no remount, no second source of
 * truth), and a single activation from either surface dispatches the SAME
 * handler with the breakpoint id, the toggled target state and the invoking
 * element — which is still in the document and focusable, so focus can go
 * back to it when the action finishes.
 *
 * What a confirmed toggle writes (CON-015) and what a failed write does
 * (CON-016) are other elements' tests; nothing here persists anything.
 */
import { act, useState, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BreakpointCardMenu } from "../BreakpointCardMenu";
import { BreakpointInspectorActions } from "../BreakpointInspectorActions";
import type { BreakpointLifecycleState, BreakpointSummary } from "@/shell/breakpointRemoval";
import type { ObsoleteToggleRequest } from "@/shell/breakpointObsoleteToggle";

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

const byTestId = (id: string) => container.querySelector<HTMLButtonElement>(`[data-testid="${id}"]`)!;
const openMenu = async () => {
  await act(async () => {
    byTestId("bp-card-menu-trigger").click();
  });
};

/** Both surfaces for the same breakpoint, wired to one handler — the state
 * lives outside them so a lifecycle change is a re-render, not a remount. */
function Surfaces({
  initialState,
  onObsoleteToggle,
  onRemove = vi.fn(),
}: {
  initialState: BreakpointLifecycleState;
  onObsoleteToggle: (request: ObsoleteToggleRequest) => void;
  onRemove?: (breakpoint: BreakpointSummary, trigger: HTMLElement) => void;
}) {
  const [lifecycleState, setLifecycleState] = useState(initialState);
  const breakpoint: BreakpointSummary = { ...BREAKPOINT, lifecycleState };
  return (
    <div>
      <button type="button" data-testid="flip" onClick={() => setLifecycleState("obsolete")}>
        flip to obsolete
      </button>
      <div className="bp-pipeline-card">
        <BreakpointCardMenu breakpoint={breakpoint} onObsoleteToggle={onObsoleteToggle} onRemove={onRemove} />
      </div>
      <BreakpointInspectorActions
        breakpoint={breakpoint}
        onObsoleteToggle={onObsoleteToggle}
        onRemove={onRemove}
      />
    </div>
  );
}

describe("breakpoint obsolete-toggle trigger", () => {
  for (const [state, label] of [
    ["active", "Mark obsolete"],
    ["obsolete", "Restore"],
  ] as const) {
    it(`is the first card-menu entry and an inspector action, labelled "${label}" (${state})`, async () => {
      render(<Surfaces initialState={state} onObsoleteToggle={vi.fn()} />);
      await openMenu();

      const items = [...container.querySelectorAll('[role="menuitem"]')];
      expect(items.map((item) => item.textContent)).toEqual([label, "Remove"]);
      expect(items[0]).toBe(byTestId("bp-card-menu-lifecycle-toggle"));
      expect(items[0]?.getAttribute("data-spec-id")).toBe("CON-005");

      const inspector = [...container.querySelectorAll(".bp-inspector-actions button")];
      expect(inspector.map((button) => button.textContent)).toEqual([label, "Remove"]);
      expect(inspector[0]).toBe(byTestId("bp-inspector-lifecycle-toggle"));
    });

    for (const surface of ["card-menu", "inspector"] as const) {
      const triggerId = surface === "card-menu" ? "bp-card-menu-lifecycle-toggle" : "bp-inspector-lifecycle-toggle";

      it(`dispatches one request with the breakpoint id and the invoking trigger from the ${surface} (${state})`, async () => {
        const onObsoleteToggle = vi.fn();
        const onRemove = vi.fn();
        render(<Surfaces initialState={state} onObsoleteToggle={onObsoleteToggle} onRemove={onRemove} />);
        await openMenu();

        const trigger = byTestId(triggerId);
        await act(async () => {
          trigger.click();
        });

        expect(onObsoleteToggle).toHaveBeenCalledTimes(1);
        expect(onRemove).not.toHaveBeenCalled();
        const request: ObsoleteToggleRequest = onObsoleteToggle.mock.calls[0][0];
        expect(request).toMatchObject({
          breakpointId: "BP-7",
          currentState: state,
          targetState: state === "active" ? "obsolete" : "active",
          surface,
        });
        // The reference is the element that was activated, still in the
        // document — focus restore has something to go back to.
        expect(request.trigger).toBe(trigger);
        expect(request.trigger?.isConnected).toBe(true);
        request.trigger?.focus();
        expect(document.activeElement).toBe(trigger);
      });
    }
  }

  it("re-resolves both labels from lifecycle_state on every render", async () => {
    render(<Surfaces initialState="active" onObsoleteToggle={vi.fn()} />);
    await openMenu();
    const menuItem = byTestId("bp-card-menu-lifecycle-toggle");
    const inspectorAction = byTestId("bp-inspector-lifecycle-toggle");
    expect([menuItem.textContent, inspectorAction.textContent]).toEqual(["Mark obsolete", "Mark obsolete"]);

    await act(async () => {
      byTestId("flip").click();
    });

    expect([menuItem.textContent, inspectorAction.textContent]).toEqual(["Restore", "Restore"]);
    // Re-rendered in place: the same nodes carry the new label, so focus and
    // the menu's open state survive the state change.
    expect(byTestId("bp-card-menu-lifecycle-toggle")).toBe(menuItem);
    expect(byTestId("bp-inspector-lifecycle-toggle")).toBe(inspectorAction);
  });

  it("dispatches the same handler from both surfaces", async () => {
    const onObsoleteToggle = vi.fn();
    render(<Surfaces initialState="active" onObsoleteToggle={onObsoleteToggle} />);
    await openMenu();

    await act(async () => {
      byTestId("bp-card-menu-lifecycle-toggle").click();
    });
    await act(async () => {
      byTestId("bp-inspector-lifecycle-toggle").click();
    });

    const requests = onObsoleteToggle.mock.calls.map((call) => call[0] as ObsoleteToggleRequest);
    expect(requests.map((request) => request.surface)).toEqual(["card-menu", "inspector"]);
    const [first, second] = requests;
    // Same action, same payload apart from where it came from: the handler
    // needs no per-surface branch.
    expect({ ...first, surface: null, trigger: null }).toEqual({ ...second, surface: null, trigger: null });
  });

  it("opening and closing the menu neither writes nor leaves focus adrift", async () => {
    const onObsoleteToggle = vi.fn();
    render(<Surfaces initialState="active" onObsoleteToggle={onObsoleteToggle} />);
    await openMenu();
    expect(document.activeElement).toBe(byTestId("bp-card-menu-lifecycle-toggle"));

    await act(async () => {
      byTestId("bp-card-menu-lifecycle-toggle").dispatchEvent(
        new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
      );
    });

    expect(container.querySelector('[role="menu"]')).toBeNull();
    expect(onObsoleteToggle).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(byTestId("bp-card-menu-trigger"));
  });
});
