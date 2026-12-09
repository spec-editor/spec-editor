// @vitest-environment jsdom
/**
 * @implements CON-020
 *
 * A loading indicator is finite: past the configured limit it becomes a
 * timeout error naming the source, with a retry that re-runs the request in
 * place (no page reload).
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LoadingState } from "../ui";
import { LOADING_TIMEOUT_MS } from "@/config/uiPresentation";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.useFakeTimers();
  container = document.createElement("div");
  document.body.appendChild(container);
  act(() => {
    root = createRoot(container);
  });
});

afterEach(() => {
  act(() => {
    root.unmount();
  });
  container.remove();
  vi.useRealTimers();
});

function advance(ms: number) {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
}

describe("LoadingState", () => {
  it("spins while inside the limit", () => {
    act(() => {
      root.render(<LoadingState message="Loading agents…" source="registry_get" />);
    });
    advance(LOADING_TIMEOUT_MS - 1);
    expect(container.querySelector(".spinner")).not.toBeNull();
    expect(container.querySelector('[data-testid="loading-timeout"]')).toBeNull();
  });

  it("becomes a timeout error naming the source once the limit passes", () => {
    act(() => {
      root.render(<LoadingState source="registry_get" />);
    });
    advance(LOADING_TIMEOUT_MS);
    const timeout = container.querySelector('[data-testid="loading-timeout"]');
    expect(timeout).not.toBeNull();
    expect(container.querySelector(".spinner")).toBeNull();
    expect(timeout?.textContent).toContain("registry_get");
    expect(timeout?.textContent).toContain("10");
  });

  it("carries the control's spec id inside the shared states widget", () => {
    act(() => {
      root.render(<LoadingState source="registry_get" />);
    });
    advance(LOADING_TIMEOUT_MS);
    const control = container.querySelector('[data-spec-id="CON-020"]');
    expect(control).not.toBeNull();
    expect(control?.closest('[data-spec-id="WID-011"]')).not.toBeNull();
  });

  it("retries in place and starts the limit over", () => {
    const onRetry = vi.fn();
    act(() => {
      root.render(<LoadingState source="registry_get" onRetry={onRetry} />);
    });
    advance(LOADING_TIMEOUT_MS);
    const button = container.querySelector<HTMLButtonElement>(
      '[data-testid="loading-timeout"] button',
    );
    expect(button?.textContent).toBe("Retry");
    act(() => {
      button?.click();
    });
    expect(onRetry).toHaveBeenCalledTimes(1);
    expect(container.querySelector(".spinner")).not.toBeNull();
    advance(LOADING_TIMEOUT_MS);
    expect(container.querySelector('[data-testid="loading-timeout"]')).not.toBeNull();
  });

  it("never times out when the limit is disabled", () => {
    act(() => {
      root.render(<LoadingState timeoutMs={0} />);
    });
    advance(LOADING_TIMEOUT_MS * 10);
    expect(container.querySelector(".spinner")).not.toBeNull();
  });
});
