// @vitest-environment jsdom
/** @implements COM-515 — the actual page must not mount a card per lineage child. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import Home from "@/pages/index";
import { invalidateElementList } from "@/mcp/elementList";
import { elementUpdateChannel } from "@/mcp/elementUpdateChannel";
import { journalReloadChannel } from "@/mcp/journalReloadChannel";
import { registerSpecSection } from "@/shell/specSection";
import { useSseEvents } from "@/mcp/useSseEvents";

const { mcp, callToolJson, cardRenders } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, cardRenders: vi.fn(), mcp: {
    initialize: vi.fn(async () => {}), callToolJson,
    listTools: vi.fn(async () => [{ name: "load_card" }]),
  } };
});
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: vi.fn() }));
vi.mock("@/views/element/ElementDesignText", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/views/element/ElementDesignText")>();
  return { ...actual, ElementDesignText: (props: import("@/views/element/ElementDesignText").ElementDesignTextProps) => {
    cardRenders();
    return <actual.ElementDesignText {...props} />;
  } };
});
vi.mock("@/components/sidebar/Sidebar", () => ({ Sidebar: () => <div /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
registerSpecSection();

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.stubGlobal("matchMedia", vi.fn(() => ({
    matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn(),
  })));
  invalidateElementList();
  elementUpdateChannel.reset();
  journalReloadChannel.reset();
  cardRenders.mockClear();
  vi.mocked(useSseEvents).mockClear();
  window.localStorage.clear();
  window.history.replaceState({}, "", "/?element=HLS-006&time=design&media=text&window=24h");
  const children = Array.from({ length: 9 }, (_, i) => ({
    id: `DSC-${i + 29}`, title: `Child ${i + 1}`, status: "confirmed",
    aspect: "behavior", element_type: "step", parent: "HLS-006",
  }));
  callToolJson.mockReset();
  callToolJson.mockImplementation(async (tool: string) => {
    if (tool === "get_methodology") return { aspects: [{ name: "behavior", title: "Behavior" }] };
    if (tool === "list_questions") return { questions: [] };
    if (tool === "list_all_elements") return { elements: [
      { id: "HLS-006", title: "Parent", status: "confirmed", aspect: "behavior",
        element_type: "scenario", children: children.map((child) => child.id) }, ...children,
    ] };
    if (tool === "load_card") return {
      available: true, title: "Parent", content: "Aggregate card body",
      status: "confirmed", element_type: "scenario",
      own: { plan: null, tasks: [], verify: [], deploy: null },
    };
    return {};
  });
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  invalidateElementList();
  elementUpdateChannel.reset();
  journalReloadChannel.reset();
  window.history.replaceState({}, "", "/");
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it("does not redraw the selected card when an unrelated journal event updates the page", async () => {
  await act(async () => {
    root = createRoot(container);
    root.render(<Home />);
  });
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  expect(container.querySelector('[data-view-card-id]')?.textContent).toContain("Aggregate card body");
  const before = cardRenders.mock.calls.length;
  vi.useFakeTimers();
  await act(async () => {
    for (const [callbacks] of vi.mocked(useSseEvents).mock.calls) {
      callbacks.onJournalEvent?.({ seq: 1, kind: "element/changed", ts: new Date().toISOString(), elements: ["OTHER-1"] });
    }
    await vi.advanceTimersByTimeAsync(2600);
  });
  expect(cardRenders).toHaveBeenCalledTimes(before);
  expect(callToolJson.mock.calls.filter(([tool]) => tool === "load_card")).toHaveLength(1);
});

it("loads the selected aggregate once and all nine lineage children in the shared batch", async () => {
  await act(async () => {
    root = createRoot(container);
    root.render(<Home />);
  });
  // Settle the shared tree's deferred fetch and the page's dependent effects.
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  expect(container.querySelector('[data-view-card-id]')?.textContent).toContain("Aggregate card body");
  expect(container.querySelectorAll('[data-testid="lineage-children"] [data-testid="lineage-row"]')).toHaveLength(9);
  expect(container.querySelectorAll('[data-view-card-id]')).toHaveLength(1);
  expect(callToolJson.mock.calls.filter(([tool]) => tool === "load_card")).toHaveLength(1);
  expect(callToolJson.mock.calls.filter(([tool]) => tool === "list_all_elements")).toHaveLength(1);
  expect(callToolJson.mock.calls.filter(([tool]) => tool === "element_view")).toHaveLength(0);
});
