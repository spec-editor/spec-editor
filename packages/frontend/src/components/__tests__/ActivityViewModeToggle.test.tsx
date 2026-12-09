// @vitest-environment jsdom
/**
 * CON-017: the "trajectory / details" toggle above the agent activity
 * feed — a controlled radiogroup wired to `shell/activityViewMode.ts`,
 * defaults to "trajectory", switches on click and on arrow-key navigation,
 * and never touches the network.
 */
import { act, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ActivityViewModeToggle } from "../ActivityViewModeToggle";
import { getActivityViewMode } from "@/shell/activityViewMode";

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
  window.sessionStorage.clear();
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
});

function trajectoryButton() {
  return container.querySelector<HTMLButtonElement>('[data-testid="activity-view-mode-option-trajectory"]')!;
}
function detailsButton() {
  return container.querySelector<HTMLButtonElement>('[data-testid="activity-view-mode-option-details"]')!;
}
function radiogroup() {
  return container.querySelector<HTMLDivElement>('[data-testid="activity-view-mode-toggle"]')!;
}

describe("ActivityViewModeToggle", () => {
  it("defaults to trajectory selected, with proper radiogroup/radio roles", () => {
    render(<ActivityViewModeToggle agentId="agent-1" />);
    expect(radiogroup().getAttribute("role")).toBe("radiogroup");
    expect(trajectoryButton().getAttribute("role")).toBe("radio");
    expect(trajectoryButton().getAttribute("aria-checked")).toBe("true");
    expect(detailsButton().getAttribute("aria-checked")).toBe("false");
    expect(trajectoryButton().tabIndex).toBe(0);
    expect(detailsButton().tabIndex).toBe(-1);
  });

  it("switches mode on click and persists it via the T1 store", async () => {
    render(<ActivityViewModeToggle agentId="agent-2" />);
    await act(async () => {
      detailsButton().click();
    });
    expect(detailsButton().getAttribute("aria-checked")).toBe("true");
    expect(trajectoryButton().getAttribute("aria-checked")).toBe("false");
    expect(getActivityViewMode("agent-2")).toBe("details");
  });

  it("moves selection with ArrowRight/ArrowLeft (roving tabindex, no network calls)", async () => {
    const originalFetch = globalThis.fetch;
    globalThis.fetch = (() => {
      throw new Error("ActivityViewModeToggle must not perform network calls");
    }) as typeof fetch;

    render(<ActivityViewModeToggle agentId="agent-3" />);

    await act(async () => {
      radiogroup().dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }));
    });
    expect(detailsButton().getAttribute("aria-checked")).toBe("true");

    await act(async () => {
      radiogroup().dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true }));
    });
    expect(trajectoryButton().getAttribute("aria-checked")).toBe("true");

    globalThis.fetch = originalFetch;
  });

  it("keeps modes independent per agent (each toggle instance controlled by its own agentId)", async () => {
    render(<ActivityViewModeToggle agentId="agent-4" />);
    await act(async () => {
      detailsButton().click();
    });
    expect(getActivityViewMode("agent-4")).toBe("details");
    expect(getActivityViewMode("agent-5")).toBe("trajectory");
  });
});
