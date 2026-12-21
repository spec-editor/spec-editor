// @vitest-environment jsdom
/**
 * Integration tests for QueuesIncomingPanel (WID-171): verifies registration
 * and reachability from Run (AxisMatrix / timelineSection), Agents
 * (AgentsTimelineView), and Delivery (DeliveryTabView) navigation, plus
 * side-by-side composition of RoleQueuesTable (CON-217) and
 * IncomingBacklogBreakdown (CON-218).
 *
 * @implements WID-171
 * @implements WID-171.render_queues_incoming_panel
 */
import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { callToolJson, mockMcp } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mockMcp: { callToolJson } };
});

vi.mock("@/mcp/McpContext", () => ({
  useMcp: () => mockMcp,
}));

vi.mock("@/mcp/useSseEvents", () => ({
  useSseEvents: () => undefined,
}));

import { AxisMatrix } from "@/components/AxisMatrix";
import { invalidateElementList } from "@/mcp/elementList";
import { registerOwnerInboxSection } from "@/shell/ownerInboxSection";
import { findView, getAllViews } from "@/shell/registry";
import { registerRunLogSection } from "@/shell/runLogSection";
import { registerSpecSection } from "@/shell/specSection";
import { registerTimelineSection } from "@/shell/timelineSection";
import { registerWorkspaceSection } from "@/shell/workspaceSection";
import {
  QUEUES_INCOMING_VIEW_ID,
  QueuesIncomingPanel,
  renderQueuesIncomingPanel,
} from "../QueuesIncomingPanel";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const SAMPLE_AGENTS_STATUS = {
  status: "ok",
  agents: {
    roles: [
      {
        role: "analysis-coordinator",
        state: "running",
        slots_busy: 1,
        slots_total: 2,
        in_progress: ["SRC-501"],
        queued: ["SRC-502"],
        waits_for_plan: [],
        paused: [],
        dead_runs: [],
      },
      {
        role: "delivery-coordinator",
        state: "running",
        slots_busy: 1,
        slots_total: 1,
        in_progress: ["PLAN-WID-171"],
        queued: [],
        waits_for_plan: [{ task_id: "PLAN-NEXT::T1", plan_id: "PLAN-WID-171", minutes: 3 }],
        paused: [],
        dead_runs: [],
      },
      {
        role: "coding",
        state: "running",
        slots_busy: 2,
        slots_total: 3,
        in_progress: ["PLAN-WID-171::T1", "PLAN-WID-171::T2"],
        queued: ["PLAN-WID-171::T3"],
        waits_for_plan: [],
        paused: [{ task_id: "PLAN-PAUSED::T1", actor: "operator" }],
        dead_runs: [],
      },
      {
        role: "devops",
        state: "stopped",
        slots_busy: 0,
        slots_total: 1,
        in_progress: [],
        queued: [],
        waits_for_plan: [],
        paused: [],
        dead_runs: [],
      },
      {
        role: "tester",
        state: "running",
        slots_busy: 1,
        slots_total: 2,
        in_progress: ["VERIFY-WID-171"],
        queued: [],
        waits_for_plan: [],
        paused: [],
        dead_runs: [{ task_id: "VERIFY-STALE-1", heartbeat_age_seconds: 900 }],
      },
      {
        role: "reengineer",
        state: "stopped",
        slots_busy: 0,
        slots_total: 1,
        in_progress: [],
        queued: [],
        waits_for_plan: [],
        paused: [],
        dead_runs: [],
      },
    ],
  },
};

const SAMPLE_ELEMENTS = [
  {
    id: "SRC-101",
    aspect: "sources",
    element_type: "source",
    title: "Add unified operator queues panel",
    status: "draft",
  },
  {
    id: "SRC-201",
    aspect: "sources",
    element_type: "source",
    title: "Unified queues panel (part SRC-201)",
    status: "draft",
    parent: "SRC-200",
    derived_from: ["SRC-200"],
  },
  {
    id: "SRC-BUG-301",
    aspect: "sources",
    element_type: "source",
    title: "Fix stale counter refresh on delivery card",
    status: "draft",
  },
  {
    id: "SRC-401",
    aspect: "sources",
    element_type: "source",
    title: "COM-1001: src/sample/module.py",
    status: "draft",
  },
];

const SAMPLE_ATTRIBUTES: Record<string, Record<string, unknown>> = {
  "SRC-101": { author_kind: "human", owner_approved: true },
  "SRC-201": { author_kind: "human", owner_approved: false },
  "SRC-BUG-301": { author_kind: "human", owner_approved: true },
  "SRC-401": { author_kind: "audit", detected_by: "idle_audit", owner_approved: false },
};

function configureDefaultMcpMocks() {
  const now = Date.now();
  callToolJson.mockImplementation(async (tool: string, args?: Record<string, unknown>) => {
    if (tool === "spec_editor_system" && args?.command === "agents_status_read") {
      return SAMPLE_AGENTS_STATUS;
    }
    if (tool === "list_all_elements") {
      return { elements: SAMPLE_ELEMENTS };
    }
    if (tool === "element_attributes") {
      return { attributes: SAMPLE_ATTRIBUTES };
    }
    if (tool === "inbox") {
      return { incoming: [], questions: [], open_count: 0, open_count_owner: 0 };
    }
    if (tool === "journal_query") {
      return {
        events: [
          {
            seq: 1,
            ts: new Date(now - 60_000).toISOString(),
            kind: "run/start",
            run_id: "run-1",
            agent: "coding",
            elements: ["WID-171"],
            payload: { label: "Implement WID-171" },
          },
          {
            seq: 2,
            ts: new Date(now).toISOString(),
            kind: "run/end",
            run_id: "run-1",
            payload: { outcome: "success" },
          },
        ],
      };
    }
    if (tool === "registry_get") {
      return {
        memory_backend: "local",
        agents: [{ role: "coding", team: "project", busy: 2, total: 3 }],
      };
    }
    if (tool === "pipeline_status") {
      return { engine_running: true, roles: { coding: "working" } };
    }
    if (tool === "kpi_values") {
      return { values: [] };
    }
    if (tool === "delivery_board") {
      return { lanes: [], milestones: [] };
    }
    if (tool === "summarize_runtime") {
      return { bin_seconds: 1800, event_count: 0, bins: [] };
    }
    return {};
  });
}

async function flushAsync() {
  for (let i = 0; i < 6; i++) {
    await act(async () => {
      await Promise.resolve();
    });
  }
}

function NavigationShellHarness({ initialView }: { initialView: string }) {
  const [viewMode, setViewMode] = useState(initialView);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [win, setWin] = useState("24h");
  const ActiveComponent = findView(viewMode)?.view.component;

  return (
    <main data-spec-id="SCR-006" data-testid="shell-harness" data-active-view={viewMode}>
      <AxisMatrix
        value={viewMode}
        onChange={setViewMode}
        onOpenInbox={() => setViewMode("inbox")}
      />
      <div className="panel-center" data-spec-id="WID-103" data-view-id={viewMode}>
        {ActiveComponent ? (
          <ActiveComponent
            viewMode={viewMode}
            selectedId={selectedId}
            onSelect={setSelectedId}
            setViewMode={setViewMode}
            window={win}
            setWindow={setWin}
          />
        ) : null}
      </div>
    </main>
  );
}

describe("queues incoming panel navigation", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    invalidateElementList();
    callToolJson.mockReset();
    configureDefaultMcpMocks();
    registerOwnerInboxSection();
    registerSpecSection();
    registerRunLogSection();
    registerWorkspaceSection();
    registerTimelineSection();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
    vi.restoreAllMocks();
  });

  it("registers QueuesIncomingPanel under timeline Run × Dynamic and opens it from Run, Agents, and Delivery navigation", async () => {
    const entry = findView(QUEUES_INCOMING_VIEW_ID);
    expect(entry).not.toBeNull();
    expect(entry?.section.id).toBe("timeline");
    expect(entry?.view.component).toBe(QueuesIncomingPanel);
    expect(entry?.view.timeAxis).toBe("run");
    expect(entry?.view.mediaAxis).toBe("dynamic");
    expect(entry?.view.ownInspector).toBe(true);

    // Design × Dynamic preserves its three-view capacity (Interaction, Agents, Delivery).
    const designDynamicIds = getAllViews()
      .filter((v) => v.view.timeAxis === "design" && v.view.mediaAxis === "dynamic")
      .map((v) => v.view.id);
    expect(designDynamicIds).toHaveLength(3);
    expect(designDynamicIds).toEqual(
      expect.arrayContaining(["interaction", "timeline", "delivery"]),
    );

    // Run × Dynamic includes Events, Profiler, and Queues within the 3-slot AxisMatrix menu.
    const runDynamicIds = getAllViews()
      .filter((v) => v.view.timeAxis === "run" && v.view.mediaAxis === "dynamic")
      .map((v) => v.view.id);
    expect(runDynamicIds).toEqual(["run-events", "run-profile", QUEUES_INCOMING_VIEW_ID]);

    // 1. Reachable from Run navigation (AxisMatrix Run × Dynamic → Queues tile).
    await act(async () => {
      root.render(<NavigationShellHarness initialView="run-events" />);
    });
    await flushAsync();

    const runQueuesTile = container.querySelector<HTMLButtonElement>(
      `[data-testid="axis-view-${QUEUES_INCOMING_VIEW_ID}"]`,
    );
    expect(runQueuesTile).not.toBeNull();
    expect(runQueuesTile?.textContent).toBe("Queues");

    await act(async () => {
      runQueuesTile!.click();
    });
    await flushAsync();

    expect(
      container.querySelector('[data-testid="shell-harness"]')?.getAttribute("data-active-view"),
    ).toBe(QUEUES_INCOMING_VIEW_ID);
    expect(
      container.querySelector('[data-spec-id="WID-171"][data-testid="view-queues-incoming"]'),
    ).not.toBeNull();

    // 2. Switch to Agents view and navigate back to Queues & Incoming via the Agents header button.
    const jumpToAgents = container.querySelector<HTMLButtonElement>(
      '[data-testid="queues-nav-agents"]',
    );
    expect(jumpToAgents).not.toBeNull();
    await act(async () => {
      jumpToAgents!.click();
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 15));
    });
    await flushAsync();

    expect(
      container.querySelector('[data-testid="shell-harness"]')?.getAttribute("data-active-view"),
    ).toBe("timeline");
    const agentsOpenBtn = container.querySelector<HTMLButtonElement>(
      '[data-testid="agents-open-queues-incoming"]',
    );
    expect(agentsOpenBtn).not.toBeNull();

    await act(async () => {
      agentsOpenBtn!.click();
    });
    await flushAsync();

    expect(
      container.querySelector('[data-testid="shell-harness"]')?.getAttribute("data-active-view"),
    ).toBe(QUEUES_INCOMING_VIEW_ID);
    expect(
      container.querySelector('[data-spec-id="WID-171"][data-testid="view-queues-incoming"]'),
    ).not.toBeNull();

    // 3. Switch to Delivery view and navigate back to Queues & Incoming via the Delivery bar button.
    const jumpToDelivery = container.querySelector<HTMLButtonElement>(
      '[data-testid="queues-nav-delivery"]',
    );
    expect(jumpToDelivery).not.toBeNull();
    await act(async () => {
      jumpToDelivery!.click();
    });
    await flushAsync();

    expect(
      container.querySelector('[data-testid="shell-harness"]')?.getAttribute("data-active-view"),
    ).toBe("delivery");
    const deliveryOpenBtn = container.querySelector<HTMLButtonElement>(
      '[data-testid="delivery-open-queues-incoming"]',
    );
    expect(deliveryOpenBtn).not.toBeNull();

    await act(async () => {
      deliveryOpenBtn!.click();
    });
    await flushAsync();

    expect(
      container.querySelector('[data-testid="shell-harness"]')?.getAttribute("data-active-view"),
    ).toBe(QUEUES_INCOMING_VIEW_ID);
    expect(
      container.querySelector('[data-spec-id="WID-171"][data-testid="view-queues-incoming"]'),
    ).not.toBeNull();
  });

  it("renders RoleQueuesTable and IncomingBacklogBreakdown side by side with live data and source selection", async () => {
    const onSelect = vi.fn();
    const setViewMode = vi.fn();

    await act(async () => {
      root.render(
        <main data-spec-id="SCR-006">
          {renderQueuesIncomingPanel({
            viewMode: QUEUES_INCOMING_VIEW_ID,
            selectedId: null,
            onSelect,
            setViewMode,
            window: "24h",
          })}
        </main>,
      );
    });
    await flushAsync();

    const panel = container.querySelector<HTMLElement>(
      '[data-spec-id="WID-171"][data-testid="view-queues-incoming"]',
    );
    expect(panel).not.toBeNull();
    expect(panel?.closest('[data-spec-id="SCR-006"]')).not.toBeNull();

    // Verify side-by-side two-column CSS Grid composition.
    const columns = panel!.querySelector<HTMLElement>('[data-testid="queues-incoming-columns"]');
    expect(columns).not.toBeNull();
    expect(columns!.style.display).toBe("grid");
    expect(columns!.style.gridTemplateColumns).toContain("minmax(320px, 1fr)");
    expect(columns!.children).toHaveLength(2);

    const leftCol = panel!.querySelector<HTMLElement>('[data-testid="queues-incoming-left"]');
    const rightCol = panel!.querySelector<HTMLElement>('[data-testid="queues-incoming-right"]');
    expect(leftCol).not.toBeNull();
    expect(rightCol).not.toBeNull();

    const roleTable = leftCol!.querySelector<HTMLElement>(
      '[data-spec-id="CON-217"][data-testid="role-queues-table"]',
    );
    const incomingPanel = rightCol!.querySelector<HTMLElement>(
      '[data-spec-id="CON-218"][data-testid="incoming-backlog-breakdown"]',
    );
    expect(roleTable).not.toBeNull();
    expect(incomingPanel).not.toBeNull();
    // Ensure sibling side-by-side containment under WID-171 (never nested in each other).
    expect(roleTable!.closest('[data-spec-id="WID-171"]')).toBe(panel);
    expect(incomingPanel!.closest('[data-spec-id="WID-171"]')).toBe(panel);
    expect(roleTable!.contains(incomingPanel)).toBe(false);
    expect(incomingPanel!.contains(roleTable)).toBe(false);

    // RoleQueuesTable live rows & metrics rendered.
    const codingRow = roleTable!.querySelector('[data-testid="role-queue-row-coding"]');
    expect(codingRow).not.toBeNull();
    expect(codingRow?.querySelector('[data-testid="role-cell-slots"]')?.textContent).toBe("2 / 3");
    expect(codingRow?.textContent).toContain("PLAN-WID-171::T1");

    // IncomingBacklogBreakdown categories & counts rendered.
    expect(
      incomingPanel!.querySelector('[data-testid="incoming-backlog-total"]')?.textContent,
    ).toContain("4 draft");
    expect(incomingPanel!.textContent).toContain("Human/Feature Sources");
    expect(incomingPanel!.textContent).toContain("Split Child Sources");
    expect(incomingPanel!.textContent).toContain("SRC-BUG-* Bugs");
    expect(incomingPanel!.textContent).toContain("Auto-Audit Findings");

    // Selecting a draft source row notifies the shell selection handler.
    const bugSourceBtn = Array.from(incomingPanel!.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("SRC-BUG-301"),
    );
    expect(bugSourceBtn).toBeDefined();
    await act(async () => {
      bugSourceBtn!.click();
    });
    expect(onSelect).toHaveBeenCalledWith("SRC-BUG-301");

    // Quick-jump Run Events button invokes setViewMode("run-events").
    const runNavBtn = panel!.querySelector<HTMLButtonElement>('[data-testid="queues-nav-run"]');
    expect(runNavBtn).not.toBeNull();
    await act(async () => {
      runNavBtn!.click();
    });
    expect(setViewMode).toHaveBeenCalledWith("run-events");
  });
});
