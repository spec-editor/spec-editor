// @vitest-environment jsdom
/**
 * @implements CON-006 — the confirmation dialog itself: it names the
 * breakpoint, says the action cannot be undone, gives Cancel the default
 * focus, cancels on Escape as well as on Cancel (never confirming), and
 * hands focus back to the trigger that opened it — card menu item or
 * inspector button alike.
 */
import { act, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RemoveBreakpointDialog } from "../RemoveBreakpointDialog";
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

const cancelButton = () => container.querySelector<HTMLButtonElement>('[data-testid="bp-remove-cancel"]')!;
const confirmButton = () => container.querySelector<HTMLButtonElement>('[data-testid="bp-remove-confirm"]')!;
const dialog = () => container.querySelector<HTMLDivElement>('[data-testid="bp-remove-dialog"]');

describe("RemoveBreakpointDialog", () => {
  it("carries the control's spec id and names the breakpoint it would remove", () => {
    render(<RemoveBreakpointDialog breakpoint={breakpoint()} onConfirm={vi.fn()} onCancel={vi.fn()} />);

    expect(container.firstElementChild?.getAttribute("data-spec-id")).toBe("CON-006");
    expect(dialog()?.getAttribute("role")).toBe("alertdialog");
    expect(container.textContent).toContain("Remove breakpoint?");
    expect(container.textContent).toContain("Checkout total is wrong");
    expect(container.textContent).toContain("cannot be undone");
    expect(cancelButton().textContent).toBe("Cancel");
    expect(confirmButton().textContent).toBe("Remove");
    expect(confirmButton().className.split(" ")).toContain("toolbar-btn-danger");
  });

  for (const state of ["active", "obsolete"] as BreakpointLifecycleState[]) {
    it(`gives Cancel the default focus for an ${state} breakpoint`, () => {
      render(<RemoveBreakpointDialog breakpoint={breakpoint(state)} onConfirm={vi.fn()} onCancel={vi.fn()} />);

      expect(document.activeElement).toBe(cancelButton());
    });
  }

  it("cancels on Escape without confirming", async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    render(<RemoveBreakpointDialog breakpoint={breakpoint()} onConfirm={onConfirm} onCancel={onCancel} />);

    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    });

    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("cancels on Cancel without confirming", async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    render(<RemoveBreakpointDialog breakpoint={breakpoint()} onConfirm={onConfirm} onCancel={onCancel} />);

    await act(async () => {
      cancelButton().click();
    });

    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("confirms only when the destructive button is activated", async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    render(<RemoveBreakpointDialog breakpoint={breakpoint()} onConfirm={onConfirm} onCancel={onCancel} />);

    await act(async () => {
      confirmButton().click();
    });

    expect(onConfirm).toHaveBeenCalledTimes(1);
    expect(onCancel).not.toHaveBeenCalled();
  });

  for (const trigger of ["card menu item", "inspector button"]) {
    it(`returns focus to the invoking ${trigger} when it closes`, () => {
      const triggerEl = document.createElement("button");
      triggerEl.textContent = "Remove";
      document.body.appendChild(triggerEl);
      triggerEl.focus();

      render(
        <RemoveBreakpointDialog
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
    render(
      <RemoveBreakpointDialog breakpoint={breakpoint()} busy onConfirm={vi.fn()} onCancel={onCancel} />,
    );

    expect(cancelButton().disabled).toBe(true);
    expect(confirmButton().disabled).toBe(true);

    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    });

    expect(onCancel).not.toHaveBeenCalled();
  });
});
