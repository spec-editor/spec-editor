// @vitest-environment jsdom
/** @implements REQ-099 — a pipeline write during load does not repeat the load's list_all_elements. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchElementTree, invalidateElementList, invalidateElementListAfterLoad, listLoadWindowLeft } from "@/mcp/elementList";
import { ElementTree } from "../ElementTree";

type Callbacks = {
  onElementUpdated?: (data: { action: string; elementId: string; aspect: string; source?: string }) => void;
  onJournalEvent?: (data: { seq: number; kind: string; ts: string; elements: string[] }) => void;
};
const { page, sse } = vi.hoisted(() => ({
  page: { mcp: null as unknown as { callToolJson: ReturnType<typeof vi.fn> } },
  sse: { callbacks: {} as Callbacks },
}));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => page.mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: (callbacks: Callbacks) => { sse.callbacks = callbacks; } }));
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const ELEMENTS = [{ id: "MOD-001", aspect: "modules", element_type: "module", title: "Exporter", status: "draft", parent: null, children: [] }];
const listReads = () => page.mcp.callToolJson.mock.calls.filter(([tool]) => tool === "list_all_elements").length;

beforeEach(() => {
  vi.useFakeTimers();
  invalidateElementList();
  // A fresh client is a fresh page load, with its own load window.
  page.mcp = { callToolJson: vi.fn(async () => ({ elements: ELEMENTS, unlinked_count: 0 })) };
  window.localStorage.clear();
  window.history.replaceState(null, "", "/");
  HTMLElement.prototype.scrollIntoView = vi.fn();
});
afterEach(() => {
  vi.useRealTimers();
});

describe("element list load window (REQ-099)", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(async () => {
    container = document.createElement("div");
    document.body.append(container);
    await act(async () => {
      root = createRoot(container);
      root.render(<ElementTree />);
    });
    // The light list asks one task after the mount's effects ran.
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  const journalEvent = () => sse.callbacks.onJournalEvent?.({ seq: 1, kind: "element/changed", ts: "2026-11-30T00:00:00Z", elements: ["SRC-BUG-1"] });
  const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

  it("journal events during the load cause one re-read, after the load window", async () => {
    expect(listReads()).toBe(1);
    for (let i = 0; i < 3; i++) {
      await act(async () => journalEvent());
      await advance(1_500);
    }
    expect(listReads()).toBe(1);
    await advance(10_000);
    expect(listReads()).toBe(2);
  });

  it("a journal event after the load window re-reads at once", async () => {
    await advance(10_000);
    await act(async () => journalEvent());
    await advance(300);
    expect(listReads()).toBe(2);
  });

  it("a direct write during the load still re-reads at once", async () => {
    await act(async () => {
      sse.callbacks.onElementUpdated?.({ action: "write_element", elementId: "MOD-001", aspect: "modules" });
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(listReads()).toBe(2);
  });
});

describe("invalidateElementListAfterLoad (REQ-099)", () => {
  it("keeps the load's list for panels mounting during the load, and drops it after", async () => {
    const read = async () => {
      const answer = fetchElementTree(page.mcp as never);
      await vi.advanceTimersByTimeAsync(0);
      await answer;
    };
    expect(listLoadWindowLeft(page.mcp as never)).toBe(0);
    await read();
    invalidateElementListAfterLoad(page.mcp as never);
    await read();
    expect(listReads()).toBe(1);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(listLoadWindowLeft(page.mcp as never)).toBe(0);
    await read();
    expect(listReads()).toBe(2);
  });
});
