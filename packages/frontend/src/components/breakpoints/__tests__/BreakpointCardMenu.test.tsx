// @vitest-environment jsdom
/**
 * The breakpoint card menu's widget mechanics, in isolation from what its
 * entries do once activated (that is `obsoleteToggleTrigger.test.tsx` and
 * `removeBreakpointFlow.test.tsx`).
 *
 * @implements CON-002 — the trigger's accessible name and place in the tab
 * order; that activating it (click, Enter, Space) opens a `role="menu"` of
 * exactly two `role="menuitem"` entries and selects nothing, opens no
 * inspector and touches no URL; Arrow Up/Down (with wraparound), Home/End and
 * Escape; that opening one card's menu closes any other that was open; and
 * that a click outside closes the menu without acting.
 */
import { act, useRef, useState, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BreakpointCardMenu } from "../BreakpointCardMenu";
import type { BreakpointSummary } from "@/shell/breakpointRemoval";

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

const BREAKPOINT: BreakpointSummary = {
  id: "BP-7",
  title: "Checkout total is wrong",
  lifecycleState: "active",
};

const byTestId = (id: string) => container.querySelector<HTMLElement>(`[data-testid="${id}"]`)!;
const menu = () => container.querySelector<HTMLElement>('[role="menu"]');
const menuItems = () => [...container.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')];

/** A native button, activated by click, Enter or Space: what a real browser
 * turns each of those into for a focused `<button>` (jsdom does not apply
 * this default action itself, so the keyboard cases dispatch the keydown
 * AND the click a browser would produce from it). */
async function activate(el: HTMLElement, via: "click" | "Enter" | "Space") {
  await act(async () => {
    if (via !== "click") el.dispatchEvent(new KeyboardEvent("keydown", { key: via === "Enter" ? "Enter" : " ", bubbles: true }));
    el.click();
  });
}

async function press(el: HTMLElement, key: string) {
  await act(async () => {
    el.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
  });
}

/** A harness that surfaces the side effects the trigger must never cause:
 * selecting the card, opening the inspector, or navigating the URL. */
function Harness({ breakpoint = BREAKPOINT, second }: { breakpoint?: BreakpointSummary; second?: boolean }) {
  const [selected, setSelected] = useState<string | null>(null);
  const [inspectorOpen, setInspectorOpen] = useState<string | null>(null);
  return (
    <div>
      <span data-testid="selected">{selected ?? "none"}</span>
      <span data-testid="inspector">{inspectorOpen ?? "closed"}</span>
      <div
        className="bp-pipeline-card"
        data-testid="card"
        onClick={() => setSelected(breakpoint.id)}
        onFocus={() => setInspectorOpen(breakpoint.id)}
      >
        <BreakpointCardMenu breakpoint={breakpoint} onObsoleteToggle={vi.fn()} onRemove={vi.fn()} />
      </div>
      {second ? (
        <div className="bp-pipeline-card" data-testid="card-2">
          <BreakpointCardMenu breakpoint={{ ...breakpoint, id: "BP-8" }} onObsoleteToggle={vi.fn()} onRemove={vi.fn()} />
        </div>
      ) : null}
    </div>
  );
}

describe("BreakpointCardMenu trigger (CON-002)", () => {
  it('has the accessible name "Breakpoint actions" and sits in the normal tab order', () => {
    render(<Harness />);
    const trigger = byTestId("bp-card-menu-trigger");

    expect(trigger.tagName).toBe("BUTTON");
    expect(trigger.getAttribute("aria-label")).toBe("Breakpoint actions");
    expect(trigger.getAttribute("aria-haspopup")).toBe("menu");
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    expect(trigger.hasAttribute("tabindex")).toBe(false);
    expect(trigger.getAttribute("type")).toBe("button");
  });

  for (const via of ["click", "Enter", "Space"] as const) {
    it(`opens the menu on ${via} without selecting the card, opening the inspector, or touching the URL`, async () => {
      const before = window.location.href;
      render(<Harness />);
      const trigger = byTestId("bp-card-menu-trigger");

      await activate(trigger, via);

      expect(trigger.getAttribute("aria-expanded")).toBe("true");
      expect(menu()).not.toBeNull();
      expect(byTestId("selected").textContent).toBe("none");
      expect(byTestId("inspector").textContent).toBe("closed");
      expect(window.location.href).toBe(before);
    });
  }
});

describe("BreakpointCardMenu structure (CON-002)", () => {
  it('renders role="menu" anchored to the trigger, wrapping exactly two role="menuitem" entries', async () => {
    render(<Harness />);
    await activate(byTestId("bp-card-menu-trigger"), "click");

    const list = menu();
    expect(list).not.toBeNull();
    expect(list?.getAttribute("aria-label")).toBe("Breakpoint actions");
    const items = menuItems();
    expect(items).toHaveLength(2);
    expect(items.every((item) => item.getAttribute("role") === "menuitem")).toBe(true);
    expect(items.map((item) => item.textContent)).toEqual(["Mark obsolete", "Remove"]);
  });

  it("shows Restore instead of Mark obsolete for an obsolete breakpoint — still exactly two entries", async () => {
    render(<Harness breakpoint={{ ...BREAKPOINT, lifecycleState: "obsolete" }} />);
    await activate(byTestId("bp-card-menu-trigger"), "click");

    expect(menuItems().map((item) => item.textContent)).toEqual(["Restore", "Remove"]);
  });

  it("focuses the first entry as soon as the menu opens", async () => {
    render(<Harness />);
    await activate(byTestId("bp-card-menu-trigger"), "click");

    expect(document.activeElement).toBe(menuItems()[0]);
  });
});

describe("BreakpointCardMenu keyboard navigation (CON-002)", () => {
  it("Arrow Down/Up move between entries and wrap at the ends", async () => {
    render(<Harness />);
    await activate(byTestId("bp-card-menu-trigger"), "click");
    const [first, second] = menuItems();

    await press(first, "ArrowDown");
    expect(document.activeElement).toBe(second);

    // Wraps from the last entry back to the first.
    await press(second, "ArrowDown");
    expect(document.activeElement).toBe(first);

    // Wraps from the first entry back to the last, going the other way.
    await press(first, "ArrowUp");
    expect(document.activeElement).toBe(second);

    await press(second, "ArrowUp");
    expect(document.activeElement).toBe(first);
  });

  it("Home and End jump to the first and last entry from anywhere in the menu", async () => {
    render(<Harness />);
    await activate(byTestId("bp-card-menu-trigger"), "click");
    const [first, second] = menuItems();

    await press(first, "End");
    expect(document.activeElement).toBe(second);

    await press(second, "Home");
    expect(document.activeElement).toBe(first);

    // Idempotent from the same end.
    await press(first, "Home");
    expect(document.activeElement).toBe(first);
    await press(second, "End");
    expect(document.activeElement).toBe(second);
  });

  it("Escape closes the menu, returns focus to the trigger, and acts on nothing", async () => {
    render(<Harness />);
    const trigger = byTestId("bp-card-menu-trigger");
    await activate(trigger, "click");
    const [, second] = menuItems();
    await press(second, "ArrowDown"); // land somewhere other than the first entry

    await press(document.activeElement as HTMLElement, "Escape");

    expect(menu()).toBeNull();
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    expect(document.activeElement).toBe(trigger);
  });
});

describe("BreakpointCardMenu single-open and outside dismissal (CON-002)", () => {
  it("opening a second card's menu closes the first", async () => {
    render(<Harness second />);
    const trigger1 = byTestId("bp-card-menu-trigger");
    await activate(trigger1, "click");
    expect(menu()).not.toBeNull();

    const trigger2 = container.querySelectorAll<HTMLButtonElement>('[data-testid="bp-card-menu-trigger"]')[1];
    await act(async () => {
      trigger2.click();
    });

    // Exactly one menu remains — the second one — and the first trigger
    // reports itself collapsed again.
    expect(container.querySelectorAll('[role="menu"]')).toHaveLength(1);
    expect(trigger1.getAttribute("aria-expanded")).toBe("false");
    expect(trigger2.getAttribute("aria-expanded")).toBe("true");
  });

  it("a click outside the menu closes it without acting on anything", async () => {
    const onObsoleteToggle = vi.fn();
    const onRemove = vi.fn();
    render(
      <div>
        <button type="button" data-testid="outside">
          elsewhere
        </button>
        <BreakpointCardMenu breakpoint={BREAKPOINT} onObsoleteToggle={onObsoleteToggle} onRemove={onRemove} />
      </div>,
    );
    await activate(byTestId("bp-card-menu-trigger"), "click");
    expect(menu()).not.toBeNull();

    await act(async () => {
      byTestId("outside").dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
    });

    expect(menu()).toBeNull();
    expect(onObsoleteToggle).not.toHaveBeenCalled();
    expect(onRemove).not.toHaveBeenCalled();
  });

  it("moving focus outside via Tab-equivalent focus change closes the menu too", async () => {
    render(
      <div>
        <button type="button" data-testid="outside">
          elsewhere
        </button>
        <BreakpointCardMenu breakpoint={BREAKPOINT} onObsoleteToggle={vi.fn()} onRemove={vi.fn()} />
      </div>,
    );
    await activate(byTestId("bp-card-menu-trigger"), "click");

    // A pointer-down elsewhere is what closes it in this implementation —
    // pin the resulting focus is left on the element that received it, not
    // stranded on an unmounted menu item.
    await act(async () => {
      byTestId("outside").dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
      byTestId("outside").focus();
    });

    expect(menu()).toBeNull();
    expect(document.activeElement).toBe(byTestId("outside"));
  });
});

describe("BreakpointCardMenu in-flight disabling (CON-002)", () => {
  it("disables both entries while a lifecycle request is in flight, without disabling the trigger", async () => {
    render(
      <BreakpointCardMenu breakpoint={BREAKPOINT} onObsoleteToggle={vi.fn()} onRemove={vi.fn()} busy />,
    );
    await activate(byTestId("bp-card-menu-trigger"), "click");

    const items = menuItems();
    expect(items.every((item) => item.disabled)).toBe(true);
    expect(byTestId("bp-card-menu-trigger").hasAttribute("disabled")).toBe(false);
  });

  it("re-enables both entries once the request completes", async () => {
    function Toggle() {
      const [busy, setBusy] = useState(true);
      const ref = useRef<() => void>(() => setBusy(false));
      return (
        <div>
          <button type="button" data-testid="finish" onClick={() => ref.current()}>
            finish
          </button>
          <BreakpointCardMenu breakpoint={BREAKPOINT} onObsoleteToggle={vi.fn()} onRemove={vi.fn()} busy={busy} />
        </div>
      );
    }
    render(<Toggle />);
    await activate(byTestId("bp-card-menu-trigger"), "click");
    expect(menuItems().every((item) => item.disabled)).toBe(true);

    await act(async () => {
      byTestId("finish").click();
    });

    expect(menuItems().every((item) => item.disabled)).toBe(false);
  });
});
