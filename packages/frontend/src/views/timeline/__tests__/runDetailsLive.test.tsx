// @vitest-environment jsdom
/**
 * @implements CON-212 — the open run details panel of a running run grows as an appending log.
 * @implements WID-117 — the open panel stays filled across model registry reloads.
 */
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import type { SseCallbacks } from "@/mcp/useSseEvents";
import type { AgentsJournalEvent } from "../agentsTimelineData";
import { TimelineRunDetails } from "../TimelineRunDetails";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const mcp = vi.hoisted(() => ({ callToolJson: vi.fn() }));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp, useOptionalMcp: () => mcp }));
const sse = vi.hoisted(() => ({ subscribers: new Set<{ current: SseCallbacks }>() }));
vi.mock("@/mcp/useSseEvents", async () => {
  const { useEffect, useRef } = await import("react");
  return {
    useSseEvents: (callbacks: SseCallbacks) => {
      const ref = useRef(callbacks);
      ref.current = callbacks;
      useEffect(() => {
        sse.subscribers.add(ref);
        return () => void sse.subscribers.delete(ref);
      }, []);
    },
  };
});

const event = (seq: number, kind: string, payload: Record<string, unknown> = {}, elements: string[] = []): AgentsJournalEvent => ({
  seq, kind, payload, elements, run_id: "r1", ts: new Date(Date.UTC(2026, 10, 27, 8, 0, seq)).toISOString(),
});

describe("run details of a running run", () => {
  it("running run appends new events to the log", async () => {
    const journal = [
      event(1, "run/start", { label: "Analyse" }),
      event(2, "llm/call-finished", { model: "first-model", cost_usd: 0.25 }),
    ];
    const reads: Array<{ minSeq?: number; seqs: number[] }> = [];
    mcp.callToolJson.mockImplementation(async (name: string, args: { min_seq?: number }) => {
      if (name !== "journal_query") return {};
      const events = journal.filter((e) => e.seq! >= (args.min_seq ?? 0));
      reads.push({ minSeq: args.min_seq, seqs: events.map((e) => e.seq!) });
      return { events, truncated: false };
    });
    const container = document.createElement("div");
    const root = createRoot(container);
    const text = (section: string) => container.querySelector(`[data-section="${section}"]`)?.textContent ?? "";
    const lines = () => [...container.querySelectorAll('[data-spec-id="CON-212"] > span')];
    try {
      const header = { task: "Analyse", elementIds: [], model: "first-model", cost: "$0.25" };
      await act(async () => root.render(createElement(TimelineRunDetails, { runId: "r1", header })));
      const before = lines();
      const beforeText = before.map((node) => node.textContent);
      expect(before).toHaveLength(2);

      journal.push(
        event(3, "element/changed", {}, ["MOD-1"]),
        event(4, "llm/call-finished", { model: "second-model", cost_usd: 0.5 }),
      );
      await act(async () => {
        for (const s of sse.subscribers) {
          s.current.onJournalEvent?.({ seq: 4, kind: "llm/call-finished", ts: journal[3].ts, elements: [], run_id: "r1" });
        }
      });

      const after = lines();
      expect(after).toHaveLength(4);
      before.forEach((node, i) => {
        expect(after[i]).toBe(node);
        expect(node.textContent).toBe(beforeText[i]);
      });
      expect(after[2].textContent).toContain("element/changed — MOD-1");
      expect(after[3].textContent).toContain("llm/call-finished — second-model");
      expect(text("cost")).toContain("$0.75");
      expect(text("changes")).toContain("(1)");
      expect(text("model")).toContain("first-model, second-model");
      expect(text("facts")).toContain("second-model");
      expect(text("facts")).toContain("$0.75");
      expect(reads).toEqual([
        { minSeq: undefined, seqs: [1, 2] },
        { minSeq: 3, seqs: [3, 4] },
      ]);
    } finally {
      act(() => root.unmount());
    }
  });

  it("run details keep log lines across registry reloads", async () => {
    vi.useFakeTimers();
    const journal = [
      event(1, "run/start", { label: "Analyse" }),
      event(2, "llm/call-finished", { model: "first-model", cost_usd: 0.25 }),
    ];
    let registryReads = 0;
    let answer: (displayName: string) => void = () => undefined;
    mcp.callToolJson.mockImplementation((name: string) => {
      if (name === "journal_query") return Promise.resolve({ events: journal, truncated: false });
      if (name !== "registry_get") return Promise.resolve({});
      registryReads += 1;
      return new Promise((resolve) => {
        answer = (displayName) => resolve({ models: [{ id: "first-model", display_name: displayName }] });
      });
    });
    const container = document.createElement("div");
    const root = createRoot(container);
    const lines = () => [...container.querySelectorAll('[data-spec-id="CON-212"] > span')];
    const removed: Node[] = [];
    let observer: MutationObserver | undefined;
    try {
      const header = { task: "Analyse", elementIds: [], model: "first-model" };
      await act(async () => root.render(createElement(TimelineRunDetails, { runId: "r1", header })));
      await act(async () => answer("Original name"));
      const shown = lines();
      expect(shown).toHaveLength(2);
      expect(shown[1].textContent).toContain("Original name");
      observer = new MutationObserver((records) => {
        for (const r of records) removed.push(...r.removedNodes);
      });
      observer.observe(container, { childList: true, subtree: true });
      const expectSameLines = () => {
        expect(lines()).toHaveLength(2);
        lines().forEach((node, i) => expect(node).toBe(shown[i]));
      };

      for (const [reload, name] of ["Original name", "Original name", "Original name", "Renamed model"].entries()) {
        await act(async () => {
          for (const s of sse.subscribers) {
            s.current.onJournalEvent?.({ seq: 10 + reload, kind: "registry/changed", ts: journal[1].ts, elements: [], run_id: "other" });
          }
          await vi.advanceTimersByTimeAsync(1000);
        });
        // The reload is in flight: the panel still shows its lines.
        expect(registryReads).toBe(reload + 2);
        expectSameLines();
        await act(async () => answer(name));
        expectSameLines();
        expect(lines()[1].textContent).toContain(name);
      }

      for (const node of shown) expect(removed).not.toContain(node);
      expect(removed.some((node) => node instanceof Element && node.querySelector('[data-spec-id="CON-212"]'))).toBe(false);
      expect(container.querySelector(".timeline-run-details-loading")).toBeNull();
      expect(lines()[1].textContent).not.toContain("Original name");
      expect(container.querySelector('[data-section="model"]')?.textContent).toContain("Renamed model");
      expect(container.querySelector('[data-section="facts"]')?.textContent).toContain("Renamed model");
    } finally {
      observer?.disconnect();
      act(() => root.unmount());
      vi.useRealTimers();
    }
  });
});
