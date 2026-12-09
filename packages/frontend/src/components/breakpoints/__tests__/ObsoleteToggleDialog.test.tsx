// @vitest-environment jsdom
/**
 * @implements CON-005 — the confirmation step itself: it names the
 * breakpoint and the lifecycle state the action moves it to, gives Cancel
 * the default focus, cancels on Escape as well as on Cancel without ever
 * calling `onConfirm` (no persistence call), and hands focus back to the
 * invoking trigger — card menu item or inspector button alike, the element
 * the trigger (T2) captured.
 */
import { act, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ObsoleteToggleDialog } from "../ObsoleteToggleDialog";
import type { BreakpointLifecycleState, BreakpointSummary } from "@/shell/breakpointRemoval";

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

function breakpoint(lifecycleState: BreakpointLifecycleState = "active"): BreakpointSummary {
  return { id: "BP-7", title: "Checkout total is wrong", lifecycleState };
}

const cancelButton = () => container.querySelector<HTMLButtonElement>('[data-testid="bp-obsolete-toggle-cancel"]')!;
const confirmButton = () =>
  container.querySelector<HTMLButtonElement>('[data-testid="bp-obsolete-toggle-confirm"]')!;
const dialog = () => container.querySelector<HTMLDivElement>('[data-testid="bp-obsolete-toggle-dialog"]');

describe("ObsoleteToggleDialog", () => {
  it("carries the control's spec id and names the breakpoint and the target state (active → obsolete)", () => {
    render(<ObsoleteToggleDialog breakpoint={breakpoint("active")} onConfirm={vi.fn()} onCancel={vi.fn()} />);

    expect(container.firstElementChild?.getAttribute("data-spec-id")).toBe("CON-005");
    expect(dialog()?.getAttribute("role")).toBe("alertdialog");
    expect(container.textContent).toContain("Mark obsolete breakpoint?");
    expect(container.textContent).toContain("Checkout total is wrong");
    expect(container.textContent).toContain("marked obsolete");
    expect(cancelButton().textContent).toBe("Cancel");
    expect(confirmButton().textContent).toBe("Mark obsolete");
  });

  it("names the breakpoint and the target state for a Restore (obsolete → active)", () => {
    render(<ObsoleteToggleDialog breakpoint={breakpoint("obsolete")} onConfirm={vi.fn()} onCancel={vi.fn()} />);

    expect(container.textContent).toContain("Restore breakpoint?");
    expect(container.textContent).toContain("Checkout total is wrong");
    expect(container.textContent).toContain("restored to active");
    expect(confirmButton().textContent).toBe("Restore");
  });

  for (const state of ["active", "obsolete"] as BreakpointLifecycleState[]) {
    it(`gives Cancel the default focus for an ${state} breakpoint`, () => {
      render(<ObsoleteToggleDialog breakpoint={breakpoint(state)} onConfirm={vi.fn()} onCancel={vi.fn()} />);

      expect(document.activeElement).toBe(cancelButton());
    });
  }

  it("cancels on Escape without confirming or persisting anything", async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    render(<ObsoleteToggleDialog breakpoint={breakpoint()} onConfirm={onConfirm} onCancel={onCancel} />);

    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    });

    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("cancels on Cancel without confirming or persisting anything", async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    render(<ObsoleteToggleDialog breakpoint={breakpoint()} onConfirm={onConfirm} onCancel={onCancel} />);

    await act(async () => {
      cancelButton().click();
    });

    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("invokes the persistence action (T4) only when Confirm is activated", async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    render(<ObsoleteToggleDialog breakpoint={breakpoint()} onConfirm={onConfirm} onCancel={onCancel} />);

    await act(async () => {
      confirmButton().click();
    });

    expect(onConfirm).toHaveBeenCalledTimes(1);
    expect(onCancel).not.toHaveBeenCalled();
  });

  for (const trigger of ["card menu item", "inspector button"]) {
    it(`returns focus to the invoking ${trigger} (T2's captured trigger) when it closes`, () => {
      const triggerEl = document.createElement("button");
      triggerEl.textContent = "Mark obsolete";
      document.body.appendChild(triggerEl);
      triggerEl.focus();

      render(
        <ObsoleteToggleDialog
          breakpoint={breakpoint()}
          onConfirm={vi.fn()}
          onCancel={vi.fn()}
          returnFocusTo={triggerEl}
        />,
      );
      expect(document.activeElement).toBe(cancelButton());

      act(() => root?.unmount());
      root = undefined;

      expect(document.activeElement).toBe(triggerEl);
      triggerEl.remove();
    });
  }

  it("disables both buttons and ignores Escape while the write is in flight", async () => {
    const onCancel = vi.fn();
    render(<ObsoleteToggleDialog breakpoint={breakpoint()} busy onConfirm={vi.fn()} onCancel={onCancel} />);

    expect(cancelButton().disabled).toBe(true);
    expect(confirmButton().disabled).toBe(true);

    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    });

    expect(onCancel).not.toHaveBeenCalled();
  });
});
