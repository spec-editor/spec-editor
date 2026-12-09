// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  useSseEvents,
  type JournalSseEvent,
  type SseCallbacks,
} from "../useSseEvents";

// Required for React's `act()` to run synchronously (and without its "not
// configured to support act" warning) outside of a testing-library wrapper
// — this file renders directly via `react-dom/client` (same pattern as
// `components/__tests__/Tooltip.test.tsx`).
(
  globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

type FakeListener = (event: { data: string }) => void;

/** A minimal stand-in for the browser `EventSource` — jsdom doesn't
 * implement it. Records listeners registered via `addEventListener` and
 * exposes `emit(type, data)` for tests to simulate a server push. */
class FakeEventSource {
  static instances: FakeEventSource[] = [];
  readonly url: string;
  closed = false;
  private listeners = new Map<string, FakeListener[]>();

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: FakeListener): void {
    const list = this.listeners.get(type) ?? [];
    list.push(listener);
    this.listeners.set(type, list);
  }

  removeEventListener(type: string, listener: FakeListener): void {
    const list = this.listeners.get(type);
    if (!list) return;
    this.listeners.set(
      type,
      list.filter((l) => l !== listener),
    );
  }

  close(): void {
    this.closed = true;
  }

  /** Simulate the server sending an SSE message of the given type. */
  emit(type: string, data: unknown): void {
    for (const listener of this.listeners.get(type) ?? []) {
      listener({ data: JSON.stringify(data) });
    }
  }

  static latest(): FakeEventSource {
    const instance = FakeEventSource.instances[FakeEventSource.instances.length - 1];
    if (!instance) throw new Error("no FakeEventSource was constructed");
    return instance;
  }
}

let container: HTMLDivElement;
let root: Root;
let originalEventSource: unknown;

beforeEach(() => {
  FakeEventSource.instances = [];
  originalEventSource = (globalThis as unknown as { EventSource: unknown }).EventSource;
  (globalThis as unknown as { EventSource: unknown }).EventSource = FakeEventSource;
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => {
    root?.unmount();
  });
  container.remove();
  (globalThis as unknown as { EventSource: unknown }).EventSource = originalEventSource;
});

/** Mounts a throwaway component that just calls `useSseEvents(callbacks)`,
 * and returns the `FakeEventSource` it constructed. */
function mount(callbacks: SseCallbacks): FakeEventSource {
  function Harness() {
    useSseEvents(callbacks);
    return null;
  }
  act(() => {
    root = createRoot(container);
    root.render(<Harness />);
  });
  return FakeEventSource.latest();
}

describe("useSseEvents — journal_event", () => {
  it("parses the event and calls onJournalEvent with it", () => {
    const onJournalEvent = vi.fn();
    const source = mount({ onJournalEvent });
    const payload: JournalSseEvent = {
      seq: 42,
      kind: "gate/decision",
      ts: "2026-09-20T00:00:00.000Z",
      elements: ["MOD-001"],
      agent: "reviewer-1",
      run_id: "run-1",
      payload: { decision: "approved", score: 92, auto: true },
    };

    act(() => {
      source.emit("journal_event", payload);
    });

    expect(onJournalEvent).toHaveBeenCalledTimes(1);
    expect(onJournalEvent).toHaveBeenCalledWith(payload);
  });

  it("does not require onJournalEvent to be set (no-op when absent)", () => {
    const onElementUpdated = vi.fn();
    const source = mount({ onElementUpdated });

    expect(() => {
      act(() => {
        source.emit("journal_event", { seq: 1, kind: "element/changed", ts: "t", elements: [] });
      });
    }).not.toThrow();
    expect(onElementUpdated).not.toHaveBeenCalled();
  });

  it("routes journal_event and element_updated to their own separate callbacks", () => {
    const onJournalEvent = vi.fn();
    const onElementUpdated = vi.fn();
    const source = mount({ onJournalEvent, onElementUpdated });

    act(() => {
      source.emit("element_updated", {
        action: "changed",
        elementId: "MOD-1",
        aspect: "modules",
      });
    });

    expect(onElementUpdated).toHaveBeenCalledTimes(1);
    expect(onJournalEvent).not.toHaveBeenCalled();
  });
});

describe("useSseEvents — existing callbacks still work", () => {
  it("still calls onConnected, onElementUpdated, onProjectSwitched, onDiagramGenerated", () => {
    const onConnected = vi.fn();
    const onElementUpdated = vi.fn();
    const onProjectSwitched = vi.fn();
    const onDiagramGenerated = vi.fn();
    const source = mount({
      onConnected,
      onElementUpdated,
      onProjectSwitched,
      onDiagramGenerated,
    });

    act(() => {
      source.emit("connected", { message: "SSE connection established" });
      source.emit("element_updated", { action: "changed", elementId: "MOD-1", aspect: "modules" });
      source.emit("project_switched", { project: "b", prevProject: "a" });
      source.emit("diagram_generated", { aspect: "modules", diagram_type: "graph" });
    });

    expect(onConnected).toHaveBeenCalledTimes(1);
    expect(onElementUpdated).toHaveBeenCalledWith({
      action: "changed",
      elementId: "MOD-1",
      aspect: "modules",
    });
    expect(onProjectSwitched).toHaveBeenCalledWith({ project: "b", prevProject: "a" });
    expect(onDiagramGenerated).toHaveBeenCalledWith({ aspect: "modules", diagram_type: "graph" });
  });

  it("does not subscribe in VSCode WebView mode (DSC-024)", () => {
    const original = window.location;
    Object.defineProperty(window, "location", {
      configurable: true,
      value: { ...original, protocol: "vscode-webview:" },
    });
    try {
      function Harness() {
        useSseEvents({});
        return null;
      }
      act(() => {
        root = createRoot(container);
        root.render(<Harness />);
      });
      expect(FakeEventSource.instances).toHaveLength(0);
    } finally {
      Object.defineProperty(window, "location", {
        configurable: true,
        value: original,
      });
    }
  });

  it("closes the EventSource on unmount", () => {
    const source = mount({});
    act(() => {
      root.unmount();
    });
    expect(source.closed).toBe(true);
  });
});

describe("own-write suppression (COM-1101)", () => {
  it("ignores element_updated for an own write for 2 s, then delivers it", async () => {
    const { markOwnWrite, OWN_WRITE_SUPPRESS_MS } = await import("../useSseEvents");
    expect(OWN_WRITE_SUPPRESS_MS).toBe(2000);
    vi.useFakeTimers();
    try {
      markOwnWrite("OWN-1");
      const onElementUpdated = vi.fn();
      const root = createRoot(document.createElement("div"));
      function Probe() {
        useSseEvents({ onElementUpdated });
        return null;
      }
      act(() => root.render(<Probe />));
      const es = FakeEventSource.instances[FakeEventSource.instances.length - 1];
      const payload = { action: "update", elementId: "OWN-1", aspect: "implementation" };
      es.emit("element_updated", payload);
      expect(onElementUpdated).not.toHaveBeenCalled();
      vi.advanceTimersByTime(OWN_WRITE_SUPPRESS_MS + 1);
      es.emit("element_updated", payload);
      expect(onElementUpdated).toHaveBeenCalledTimes(1);
      act(() => root.unmount());
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("one shared EventSource per URL (SRC-BUG-919)", () => {
  it("serves every hook caller from one stream and closes it with the last one", () => {
    const first = vi.fn();
    const second = vi.fn();
    function Two({ showSecond }: { showSecond: boolean }) {
      return (
        <>
          <One callback={first} />
          {showSecond && <One callback={second} />}
        </>
      );
    }
    function One({ callback }: { callback: (d: JournalSseEvent) => void }) {
      useSseEvents({ onJournalEvent: callback });
      return null;
    }
    act(() => {
      root = createRoot(container);
      root.render(<Two showSecond />);
    });
    expect(FakeEventSource.instances).toHaveLength(1);
    const source = FakeEventSource.latest();
    act(() => {
      source.emit("journal_event", { seq: 1, kind: "k", ts: "t", elements: [] });
    });
    expect(first).toHaveBeenCalledTimes(1);
    expect(second).toHaveBeenCalledTimes(1);

    act(() => {
      root.render(<Two showSecond={false} />);
    });
    expect(source.closed).toBe(false);
    act(() => {
      root.unmount();
    });
    expect(source.closed).toBe(true);
  });
});
