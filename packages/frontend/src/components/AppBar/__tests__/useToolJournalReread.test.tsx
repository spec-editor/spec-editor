// @vitest-environment jsdom
/**
 * @implements REQ-099 — journal events during load do not repeat a load-time read.
 * @implements REQ-507 — screen tool readers re-read only on relevant journal events or reuse time and share one answer.
 */
import { act, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { JournalSseEvent } from "@/mcp/useSseEvents";
import { AgentsPipelineHeader } from "@/views/timeline/AgentsPipelineHeader";
import { useAgentTeams } from "@/views/timeline/agentTeams";
import { useModelFormatter } from "@/views/timeline/modelFormatter";
import { PIPELINE_TIMEOUT_MS, useTool } from "../pipelineData";

type JournalCallback = { current: { onJournalEvent?: (event?: JournalSseEvent) => void } };

const { mcp, journal } = vi.hoisted(() => {
  const subscribers = new Set<JournalCallback>();
  return {
    mcp: { callToolJson: vi.fn() },
    journal: {
      subscribers,
      emit: (event?: JournalSseEvent) => {
        for (const subscriber of [...subscribers]) subscriber.current.onJournalEvent?.(event);
      },
    },
  };
});
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", async () => {
  const { useEffect, useRef } = await import("react");
  return {
    useSseEvents: (callbacks: { onJournalEvent?: (event?: JournalSseEvent) => void }) => {
      const ref = useRef(callbacks);
      ref.current = callbacks;
      useEffect(() => {
        journal.subscribers.add(ref);
        return () => {
          journal.subscribers.delete(ref);
        };
      }, []);
    },
  };
});
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let root: Root;
let container: HTMLDivElement;
afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.useRealTimers();
  mcp.callToolJson.mockReset();
});

async function renderNode(element: ReactElement) {
  container = document.createElement("div");
  document.body.append(container);
  await act(async () => {
    root = createRoot(container);
    root.render(element);
  });
}

async function mount(name: string, reuseMs: number) {
  function Probe() {
    useTool(name, {}, true, reuseMs);
    return null;
  }
  await renderNode(<Probe />);
}

async function journalEvents(count: number, everyMs: number, eventOf?: (index: number) => JournalSseEvent) {
  for (let i = 0; i < count; i++) {
    await act(async () => {
      journal.emit(eventOf?.(i));
      await vi.advanceTimersByTimeAsync(everyMs);
    });
  }
}

function TimelineRegistryProbe() {
  const teamOf = useAgentTeams();
  const formatModel = useModelFormatter();
  return (
    <div>
      <AgentsPipelineHeader />
      <div data-testid="probe-team">{teamOf("coder") ?? ""}</div>
      <div data-testid="probe-model">{formatModel("claude-sonnet-5-5")}</div>
    </div>
  );
}

function registryCalls() {
  return mcp.callToolJson.mock.calls.filter(([name]) => name === "registry_get");
}

describe("useTool journal re-reads (REQ-099)", () => {
  it("journal events inside the reuse window wait for it instead of calling pipeline_status again", async () => {
    vi.useFakeTimers();
    mcp.callToolJson.mockResolvedValue({ engine_running: true, roles: {} });
    await mount("pipeline_status", PIPELINE_TIMEOUT_MS);
    expect(mcp.callToolJson).toHaveBeenCalledTimes(1);
    await journalEvents(3, 1_500);
    expect(mcp.callToolJson).toHaveBeenCalledTimes(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(PIPELINE_TIMEOUT_MS);
    });
    expect(mcp.callToolJson).toHaveBeenCalledTimes(2);
  });

  it("a reader without a reuse window still re-reads once per journal burst", async () => {
    vi.useFakeTimers();
    mcp.callToolJson.mockResolvedValue({ calls: [] });
    await mount("tool_usage", 0);
    expect(mcp.callToolJson).toHaveBeenCalledTimes(1);
    await journalEvents(1, 1_500);
    expect(mcp.callToolJson).toHaveBeenCalledTimes(2);
  });
});

describe("timeline registry_get journal re-reads (REQ-507)", () => {
  it("unrelated journal events do not re-read registry_get", async () => {
    vi.useFakeTimers();
    mcp.callToolJson.mockImplementation(async (name: string) => {
      if (name === "pipeline_status") return { engine_running: true, roles: { coder: "working" } };
      if (name === "registry_get") {
        return {
          memory_backend: "local",
          agents: [{ key: "coder", role: "coder", team: "project", busy: 1, total: 2 }],
          models: [{ id: "claude-sonnet-5-5", display_name: "Sonnet 5.5" }],
        };
      }
      throw new Error(`Unexpected tool: ${name}`);
    });

    await renderNode(<TimelineRegistryProbe />);
    expect(registryCalls()).toHaveLength(1);
    expect(registryCalls()[0][1]).toEqual({ fields: "timeline" });
    expect(container.querySelector('[data-testid="pipeline-memory-backend"]')?.textContent).toContain("local");
    expect(container.querySelector('[data-testid="pipeline-role-row"]')?.textContent).toBe("coder: 1/2 slots");
    expect(container.querySelector('[data-testid="probe-team"]')?.textContent).toBe("project");
    expect(container.querySelector('[data-testid="probe-model"]')?.textContent).toBe("Sonnet 5.5");

    const unrelatedKinds = [
      "run/start",
      "tool/call",
      "tool/result",
      "llm/call-finished",
      "agent/heartbeat",
      "element/changed",
      "mcp/tool_called",
      "run/end",
      "config/version",
      "loop/heartbeat",
    ];
    await journalEvents(60, 1_000, (i) => ({
      seq: i + 1,
      kind: unrelatedKinds[i % unrelatedKinds.length],
      ts: new Date(Date.now()).toISOString(),
      elements: [],
    }));

    expect(registryCalls()).toHaveLength(1);
  });

  it("registry-changing journal event triggers one shared re-read", async () => {
    vi.useFakeTimers();
    let registryResponse = {
      memory_backend: "local",
      agents: [{ key: "coder", role: "coder", team: "project", busy: 1, total: 2 }],
      models: [{ id: "claude-sonnet-5-5", display_name: "Sonnet 5.5" }],
    };
    mcp.callToolJson.mockImplementation(async (name: string) => {
      if (name === "pipeline_status") return { engine_running: true, roles: { coder: "working" } };
      if (name === "registry_get") return registryResponse;
      throw new Error(`Unexpected tool: ${name}`);
    });

    await renderNode(<TimelineRegistryProbe />);
    expect(registryCalls()).toHaveLength(1);
    expect(container.querySelector('[data-testid="pipeline-memory-backend"]')?.textContent).toContain("local");
    expect(container.querySelector('[data-testid="probe-team"]')?.textContent).toBe("project");
    expect(container.querySelector('[data-testid="probe-model"]')?.textContent).toBe("Sonnet 5.5");

    registryResponse = {
      memory_backend: "sqlite",
      agents: [
        { key: "coder", role: "coder", team: "product", busy: 2, total: 3 },
        { key: "reviewer", role: "reviewer", team: "product", busy: 0, total: 1 },
      ],
      models: [{ id: "claude-sonnet-5-5", display_name: "Sonnet 5.5 Updated" }],
    };

    await journalEvents(1, 1_500, () => ({
      seq: 100,
      kind: "role/changed",
      ts: new Date(Date.now()).toISOString(),
      elements: [],
    }));

    expect(registryCalls()).toHaveLength(2);
    expect(container.querySelector('[data-testid="pipeline-memory-backend"]')?.textContent).toContain("sqlite");
    expect(container.querySelectorAll('[data-testid="pipeline-role-row"]')).toHaveLength(2);
    expect(container.querySelector('[data-testid="probe-team"]')?.textContent).toBe("product");
    expect(container.querySelector('[data-testid="probe-model"]')?.textContent).toBe("Sonnet 5.5 Updated");

    registryResponse = {
      memory_backend: "sqlite",
      agents: [{ key: "coder", role: "coder", team: "project", busy: 0, total: 3 }],
      models: [{ id: "claude-sonnet-5-5", display_name: "Sonnet 5.5 Paused" }],
    };

    await journalEvents(1, 1_500, () => ({
      seq: 101,
      kind: "agent/paused",
      ts: new Date(Date.now()).toISOString(),
      elements: [],
    }));

    expect(registryCalls()).toHaveLength(3);
    expect(container.querySelectorAll('[data-testid="pipeline-role-row"]')).toHaveLength(1);
    expect(container.querySelector('[data-testid="probe-team"]')?.textContent).toBe("project");
    expect(container.querySelector('[data-testid="probe-model"]')?.textContent).toBe("Sonnet 5.5 Paused");
  });
});
