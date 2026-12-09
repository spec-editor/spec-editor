// @implements WID-031 — exactly one trigger across views, absent when bootstrap failed,
// hover highlights the nearest data-spec-id ancestor, Esc / re-trigger exit with nothing sent.
import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const TABS = ["spec", "graph", "trace"] as const;

/** Stand-in view router: sidebar tabs that swap the active view. */
function Views() {
  const [tab, setTab] = useState<(typeof TABS)[number]>("spec");
  return (
    <div data-spec-id="SCR-006">
      {TABS.map((t) => (
        <button key={t} type="button" data-tab={t} onClick={() => setTab(t)}>
          {t}
        </button>
      ))}
      <section data-spec-id={`VIEW-${tab}`}>
        <span data-testid="leaf">{tab} content</span>
      </section>
    </div>
  );
}

let container: HTMLDivElement;
let root: Root;
let fetchSpy: ReturnType<typeof vi.fn>;

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  fetchSpy = vi.fn();
  vi.stubGlobal("fetch", fetchSpy);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
});

async function mount(initBreakpoints: () => Promise<boolean>) {
  await act(async () => {
    root.render(
      <App breakpointsReady={initBreakpoints()}>
        <Views />
      </App>,
    );
  });
}

const triggers = () => container.querySelectorAll('[data-spec-id="WID-031"]');
const overlay = () => container.querySelector("[data-breakpoint-overlay]");
const highlight = () => container.querySelector("[data-breakpoint-highlight]");
const press = (init: KeyboardEventInit) =>
  act(() => {
    window.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, ...init }));
  });

describe("breakpoint capture affordance (WID-031)", () => {
  it("renders exactly one trigger across every sidebar tab/view", async () => {
    await mount(async () => true);
    for (const t of TABS) {
      act(() => (container.querySelector(`[data-tab="${t}"]`) as HTMLButtonElement).click());
      expect(container.querySelector(`[data-spec-id="VIEW-${t}"]`)).not.toBeNull();
      expect(triggers()).toHaveLength(1);
    }
  });

  it("is absent from the DOM when initBreakpoints() resolves false", async () => {
    await mount(async () => false);
    expect(triggers()).toHaveLength(0);
    expect(overlay()).toBeNull();
    expect(container.querySelector('[data-spec-id="SCR-006"]')).not.toBeNull();
    press({ key: "B", ctrlKey: true, shiftKey: true });
    expect(overlay()).toBeNull();
  });

  it("highlights the nearest data-spec-id ancestor and shows its id in capture mode", async () => {
    await mount(async () => true);
    act(() => (triggers()[0] as HTMLButtonElement).click());
    expect(overlay()).not.toBeNull();
    expect(triggers()[0].getAttribute("aria-pressed")).toBe("true");

    const leaf = container.querySelector('[data-testid="leaf"]')!;
    act(() => {
      leaf.dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
    });
    expect(highlight()?.textContent).toBe("VIEW-spec");
  });

  it("Esc exits capture mode with no frame sent", async () => {
    await mount(async () => true);
    press({ key: "B", ctrlKey: true, shiftKey: true });
    expect(overlay()).not.toBeNull();
    press({ key: "Escape" });
    expect(overlay()).toBeNull();
    expect(triggers()).toHaveLength(1);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("re-activating the trigger exits capture mode with no frame sent", async () => {
    await mount(async () => true);
    act(() => (triggers()[0] as HTMLButtonElement).click());
    expect(overlay()).not.toBeNull();
    act(() => (triggers()[0] as HTMLButtonElement).click());
    expect(overlay()).toBeNull();
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});
