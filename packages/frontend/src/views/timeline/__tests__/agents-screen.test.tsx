// @vitest-environment jsdom
/** @implements REQ-214 — render real timeline widgets while the tree is pending. */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";

const { callToolJson } = vi.hoisted(() => ({ callToolJson: vi.fn() }));
const mcp = { callToolJson };
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => undefined }));
import { AgentsTimelineView } from "@/views/AgentsTimelineView";
import { invalidateElementList } from "@/mcp/elementList";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

it("renders capsules without waiting for the tree, without accounts, side panels or console errors", async () => {
  invalidateElementList();
  const errors = vi.spyOn(console, "error").mockImplementation(() => {});
  const now = Date.now();
  callToolJson.mockImplementation(async (name: string) => {
    if (name === "list_all_elements") return new Promise(() => {});
    if (name === "journal_query") return { events: [
      { ts: new Date(now - 60_000).toISOString(), kind: "run/start", run_id: "r1", agent: "coder", elements: ["REQ-214"], payload: { label: "Fix agents" } },
      { ts: new Date(now).toISOString(), kind: "run/end", run_id: "r1", payload: { outcome: "success" } },
    ] };
    if (name === "registry_get") return { memory_backend: "local", agents: [{ role: "coder", team: "project", model: "test-model", account_id: "private-account" }] };
    if (name === "pipeline_status") return { engine_running: true, roles: {} };
    throw new Error(`Unexpected tool: ${name}`);
  });
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  try {
    await act(async () => {
      root.render(<AgentsTimelineView selectedId="REQ-214" onSelect={vi.fn()} setViewMode={vi.fn()} window="24h" />);
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(host.querySelector(".timeline-axis")).not.toBeNull();
    expect(host.querySelector(".timeline-capsule")).not.toBeNull();
    expect(host.querySelector(".agents-pipeline-side")).toBeNull();
    expect(host.textContent).not.toContain("private-account");
    expect(callToolJson.mock.calls.find(([name]) => name === "journal_query")?.[1]).toMatchObject({ fields: "summary" });
    expect(errors).not.toHaveBeenCalled();
  } finally {
    act(() => root.unmount());
    host.remove();
    errors.mockRestore();
  }
});

it("timeline whole window: reads every page and shows no notice for a full window", async () => {
  invalidateElementList();
  const now = Date.now();
  const calls: Array<Record<string, unknown>> = [];
  callToolJson.mockImplementation(async (name: string, args: Record<string, unknown>) => {
    if (name === "list_all_elements") return { elements: [] };
    if (name === "journal_query") {
      calls.push(args);
      if (!args.min_seq) return { truncated: true, events: [{ seq: 1, ts: new Date(now - 60_000).toISOString(), kind: "run/start", run_id: "r1", agent: "coder", payload: { label: "Old run" } }] };
      return { truncated: false, events: [{ seq: 2, ts: new Date(now).toISOString(), kind: "run/end", run_id: "r1", payload: { outcome: "success" } }] };
    }
    if (name === "registry_get") return { agents: [] };
    if (name === "pipeline_status") return { engine_running: true, roles: {} };
    throw new Error(`Unexpected tool: ${name}`);
  });
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  try {
    await act(async () => {
      root.render(<AgentsTimelineView selectedId={null} onSelect={vi.fn()} setViewMode={vi.fn()} window="24h" />);
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(calls.length).toBe(2);
    expect(calls[1].min_seq).toBe(2);
    expect(host.querySelector(".timeline-capsule")).not.toBeNull();
    expect(host.querySelector(".agents-timeline-cut-notice")).toBeNull();
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

/** @implements WID-139 */
it("timeline window cut notice: names the earliest shown event time when the window cannot be read in full", async () => {
  invalidateElementList();
  const now = Date.now();
  const first = now - 60_000;
  callToolJson.mockImplementation(async (name: string) => {
    if (name === "list_all_elements") return { elements: [] };
    if (name === "journal_query") {
      // A cut page with no seq to resume from: the window cannot be read further.
      return { truncated: true, events: [{ ts: new Date(first).toISOString(), kind: "run/start", run_id: "r1", agent: "coder", payload: { label: "Newest run" } }] };
    }
    if (name === "registry_get") return { agents: [] };
    if (name === "pipeline_status") return { engine_running: true, roles: {} };
    throw new Error(`Unexpected tool: ${name}`);
  });
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  try {
    await act(async () => {
      root.render(<AgentsTimelineView selectedId={null} onSelect={vi.fn()} setViewMode={vi.fn()} window="24h" />);
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    const notice = host.querySelector('[data-spec-id="WID-139"]');
    expect(notice).not.toBeNull();
    expect(notice!.textContent).toContain(new Date(first).toLocaleString());
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});
