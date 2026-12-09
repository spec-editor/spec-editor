// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  HOVER_HIDE_DELAY_MS,
  HOVER_SHOW_DELAY_MS,
  useTimelineElementDetails,
  type UseTimelineElementDetailsResult,
} from "../useTimelineElementDetails";
import type { TimelineElementDetails } from "../timelineDetails";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const A: TimelineElementDetails = { id: "a", what: "deploy-a" };
const B: TimelineElementDetails = { id: "b", what: "deploy-b" };

let container: HTMLDivElement;
let root: Root;

/** Mounts the hook with live, mutable options and returns a getter for its
 * latest render's result — same pattern as `pluginsReady.test.tsx`. */
function renderTimelineDetailsHook(initialDomain: { domainStart: number; domainEnd: number }) {
  let captured: UseTimelineElementDetailsResult;
  let domain = initialDomain;
  function Harness() {
    captured = useTimelineElementDetails(domain);
    return null;
  }
  act(() => {
    root.render(<Harness />);
  });
  return {
    get: () => captured,
    setDomain: (next: { domainStart: number; domainEnd: number }) => {
      domain = next;
      act(() => {
        root.render(<Harness />);
      });
    },
  };
}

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

describe("useTimelineElementDetails — show/hide delay", () => {
  it("does not show the card before showDelayMs has elapsed", () => {
    const h = renderTimelineDetailsHook({ domainStart: 0, domainEnd: 1000 });
    act(() => {
      h.get().getMarkerProps(A).onPointerEnter({ clientX: 10, clientY: 20 });
    });
    act(() => {
      vi.advanceTimersByTime(HOVER_SHOW_DELAY_MS - 1);
    });
    expect(h.get().hover).toBeNull();
  });

  it("shows the hovered element's details once showDelayMs elapses", () => {
    const h = renderTimelineDetailsHook({ domainStart: 0, domainEnd: 1000 });
    act(() => {
      h.get().getMarkerProps(A).onPointerEnter({ clientX: 10, clientY: 20 });
    });
    act(() => {
      vi.advanceTimersByTime(HOVER_SHOW_DELAY_MS);
    });
    expect(h.get().hover?.details.id).toBe("a");
    expect(h.get().hover?.x).toBe(10);
    expect(h.get().hover?.y).toBe(20);
  });

  it("cancels the pending show if the pointer leaves before the delay elapses", () => {
    const h = renderTimelineDetailsHook({ domainStart: 0, domainEnd: 1000 });
    act(() => {
      h.get().getMarkerProps(A).onPointerEnter({ clientX: 10, clientY: 20 });
    });
    act(() => {
      h.get().getMarkerProps(A).onPointerLeave();
    });
    act(() => {
      vi.advanceTimersByTime(HOVER_SHOW_DELAY_MS + HOVER_HIDE_DELAY_MS);
    });
    expect(h.get().hover).toBeNull();
  });

  it("hides after hideDelayMs once the pointer leaves a shown target", () => {
    const h = renderTimelineDetailsHook({ domainStart: 0, domainEnd: 1000 });
    act(() => {
      h.get().getMarkerProps(A).onPointerEnter({ clientX: 10, clientY: 20 });
    });
    act(() => {
      vi.advanceTimersByTime(HOVER_SHOW_DELAY_MS);
    });
    act(() => {
      h.get().getMarkerProps(A).onPointerLeave();
    });
    expect(h.get().hover).not.toBeNull(); // still up during the hide grace window
    act(() => {
      vi.advanceTimersByTime(HOVER_HIDE_DELAY_MS);
    });
    expect(h.get().hover).toBeNull();
  });
});

describe("useTimelineElementDetails — adjacent-marker flicker avoidance", () => {
  it("swaps directly from one shown target to the next with no null in between", () => {
    const h = renderTimelineDetailsHook({ domainStart: 0, domainEnd: 1000 });
    act(() => {
      h.get().getMarkerProps(A).onPointerEnter({ clientX: 10, clientY: 20 });
    });
    act(() => {
      vi.advanceTimersByTime(HOVER_SHOW_DELAY_MS);
    });
    expect(h.get().hover?.details.id).toBe("a");

    // Leave A, then enter B within the hide grace window — never observed null.
    act(() => {
      h.get().getMarkerProps(A).onPointerLeave();
      h.get().getMarkerProps(B).onPointerEnter({ clientX: 50, clientY: 60 });
    });
    expect(h.get().hover?.details.id).toBe("b");

    // The stale pending hide (scheduled for A) must not fire and clear B later.
    act(() => {
      vi.advanceTimersByTime(HOVER_HIDE_DELAY_MS + HOVER_SHOW_DELAY_MS);
    });
    expect(h.get().hover?.details.id).toBe("b");
  });
});

describe("useTimelineElementDetails — hide on viewport change", () => {
  it("hides an open hover card immediately when the domain (pan/zoom) changes", () => {
    const h = renderTimelineDetailsHook({ domainStart: 0, domainEnd: 1000 });
    act(() => {
      h.get().getMarkerProps(A).onPointerEnter({ clientX: 10, clientY: 20 });
    });
    act(() => {
      vi.advanceTimersByTime(HOVER_SHOW_DELAY_MS);
    });
    expect(h.get().hover).not.toBeNull();

    h.setDomain({ domainStart: 100, domainEnd: 1100 });
    expect(h.get().hover).toBeNull();
  });
});

describe("useTimelineElementDetails — pin", () => {
  it("pins the clicked element's details until closePinned is called", () => {
    const h = renderTimelineDetailsHook({ domainStart: 0, domainEnd: 1000 });
    act(() => {
      h.get().getMarkerProps(A).onClick();
    });
    expect(h.get().pinned?.id).toBe("a");

    act(() => {
      h.get().closePinned();
    });
    expect(h.get().pinned).toBeNull();
  });

  it("clicking the already-pinned element again toggles the panel closed", () => {
    const h = renderTimelineDetailsHook({ domainStart: 0, domainEnd: 1000 });
    act(() => {
      h.get().getMarkerProps(A).onClick();
    });
    expect(h.get().pinned?.id).toBe("a");

    act(() => {
      h.get().getMarkerProps(A).onClick();
    });
    expect(h.get().pinned).toBeNull();
  });

  it("clicking a different element while one is pinned switches the panel content", () => {
    const h = renderTimelineDetailsHook({ domainStart: 0, domainEnd: 1000 });
    act(() => {
      h.get().getMarkerProps(A).onClick();
    });
    act(() => {
      h.get().getMarkerProps(B).onClick();
    });
    expect(h.get().pinned?.id).toBe("b");
  });

  it("Escape closes the pinned panel", () => {
    const h = renderTimelineDetailsHook({ domainStart: 0, domainEnd: 1000 });
    act(() => {
      h.get().getMarkerProps(A).onClick();
    });
    expect(h.get().pinned?.id).toBe("a");

    act(() => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    });
    expect(h.get().pinned).toBeNull();
  });

  it("Enter/Space on a marker activates it the same as a click", () => {
    const h = renderTimelineDetailsHook({ domainStart: 0, domainEnd: 1000 });
    const preventDefault = vi.fn();
    act(() => {
      h.get().getMarkerProps(A).onKeyDown({ key: "Enter", currentTarget: null, preventDefault });
    });
    expect(h.get().pinned?.id).toBe("a");
    expect(preventDefault).toHaveBeenCalled();
  });

  it("marks the pinned marker's props with aria-pressed=true and others false", () => {
    const h = renderTimelineDetailsHook({ domainStart: 0, domainEnd: 1000 });
    act(() => {
      h.get().getMarkerProps(A).onClick();
    });
    expect(h.get().getMarkerProps(A)["aria-pressed"]).toBe(true);
    expect(h.get().getMarkerProps(B)["aria-pressed"]).toBe(false);
  });

  it("returns focus to the triggering marker element when the panel closes", () => {
    const h = renderTimelineDetailsHook({ domainStart: 0, domainEnd: 1000 });
    const marker = document.createElement("button");
    document.body.appendChild(marker);
    marker.focus();

    act(() => {
      h.get().getMarkerProps(A).onClick({ currentTarget: marker });
    });
    act(() => {
      h.get().closePinned();
    });
    expect(document.activeElement).toBe(marker);
    marker.remove();
  });
});
