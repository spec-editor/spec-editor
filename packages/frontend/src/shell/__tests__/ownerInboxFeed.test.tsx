// @vitest-environment jsdom
/**
 * The owner feed of the shared Inbox selector: one prepared `inbox` request
 * per page load whatever the number of consumers, a minimum interval
 * between journal-driven reloads, `refresh()` (the owner acted) never
 * delayed, and the badge taken from the server's own `open_count`.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  OWNER_INBOX_MIN_RELOAD_MS,
  observationWindowMs,
  resetOwnerInboxSnapshot,
  useOwnerInboxItems,
  type OwnerInboxItemsResult,
} from "../ownerInboxSelector";

const { callToolJson, mcp, sse } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  const sse: { journal: Array<(data: unknown) => void> } = { journal: [] };
  return { callToolJson, mcp: { callToolJson }, sse };
});

vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
// Capture each consumer's journal callback so a test can fire a journal event.
vi.mock("@/mcp/useSseEvents", () => ({
  useSseEvents: (callbacks: { onJournalEvent?: (data: unknown) => void }) => {
    if (callbacks.onJournalEvent) sse.journal.push(callbacks.onJournalEvent);
  },
}));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root | undefined;
let selector: OwnerInboxItemsResult;

function Probe() {
  selector = useOwnerInboxItems();
  return null;
}

function OtherConsumer() {
  useOwnerInboxItems();
  return null;
}

const row = (id: string, status: string) => ({
  id,
  agent: "analyst",
  question: `Question ${id}`,
  truncated: false,
  options: [],
  status,
  timestamp: "2026-10-06T10:00:00+00:00",
  category: "product",
});

let feed: { open_count: number; questions: ReturnType<typeof row>[] };

const feedCalls = () => callToolJson.mock.calls.filter(([tool]) => tool === "inbox");

async function settle() {
  await act(async () => {
    for (let i = 0; i < 10; i++) await Promise.resolve();
  });
}

async function mount(node: React.ReactNode) {
  await act(async () => {
    root = createRoot(container);
    root.render(node);
  });
  await settle();
}

async function advance(ms: number) {
  await act(async () => {
    vi.advanceTimersByTime(ms);
  });
  await settle();
}

function fireJournal() {
  act(() => {
    for (const cb of sse.journal) cb({ seq: 1, kind: "task/updated", ts: "", elements: [] });
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  resetOwnerInboxSnapshot();
  sse.journal = [];
  feed = { open_count: 0, questions: [] };
  callToolJson.mockReset();
  callToolJson.mockImplementation(async (tool: string) => {
    if (tool === "inbox") return feed;
    throw new Error(`unexpected tool ${tool}`);
  });
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
  vi.useRealTimers();
});

describe("owner feed requests", () => {
  it("asks the server for the prepared feed over the page's observation window", async () => {
    window.history.replaceState(null, "", "/?window=7d");
    const before = Date.now();
    await mount(<Probe />);
    window.history.replaceState(null, "", "/");

    expect(feedCalls()).toHaveLength(1);
    const since = Date.parse(String(feedCalls()[0][1].answered_since));
    expect(before - since).toBe(observationWindowMs("7d"));
    expect(observationWindowMs("7d")).toBe(7 * 86_400_000);
    expect(callToolJson.mock.calls.some(([tool]) => tool === "list_questions")).toBe(false);
  });

  it("two consumers mounted together cause one feed request", async () => {
    await mount(
      <>
        <Probe />
        <OtherConsumer />
      </>,
    );
    expect(feedCalls()).toHaveLength(1);
  });

  it("a second reload inside five seconds makes no request; one follows at the end of the interval", async () => {
    await mount(
      <>
        <Probe />
        <OtherConsumer />
      </>,
    );
    expect(feedCalls()).toHaveLength(1);

    fireJournal();
    await advance(1000); // journal coalescing window
    expect(feedCalls()).toHaveLength(1);
    fireJournal();
    await advance(OWNER_INBOX_MIN_RELOAD_MS - 1000 - 10);
    expect(feedCalls()).toHaveLength(1);

    await advance(20);
    expect(feedCalls()).toHaveLength(2);
  });

  it("refresh() after an owner action is not delayed by the interval", async () => {
    await mount(<Probe />);
    expect(feedCalls()).toHaveLength(1);

    await act(async () => {
      selector.refresh();
    });
    await settle();
    expect(feedCalls()).toHaveLength(2);
  });
});
