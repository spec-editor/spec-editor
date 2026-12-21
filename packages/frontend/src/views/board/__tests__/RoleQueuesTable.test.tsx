// @vitest-environment jsdom
/**
 * Unit tests for RoleQueuesTable (CON-217): verifies live per-role state,
 * Busy / Total slots, queued count, waiting-for-plan count, paused/dead count,
 * active task IDs, loading state, and error/retry handling from
 * `spec_editor_system` (`agents_status_read`).
 *
 * @implements CON-217
 * @implements CON-217.render_role_queues_table
 * @implements WID-171
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { callToolJson, mockMcp } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mockMcp: { callToolJson } };
});

vi.mock("@/mcp/McpContext", () => ({
  useMcp: () => mockMcp,
}));

import {
  ROLE_QUEUE_ROLES,
  RoleQueuesTable,
  normalizeRoleQueueRows,
  renderRoleQueuesTable,
} from "../RoleQueuesTable";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const SAMPLE_AGENTS_STATUS = {
  status: "ok",
  agents: {
    loops: {
      control: { available: true, pid: 1010, age_seconds: 2.5 },
      execution: [{ role: null, available: true, pid: 2020 }],
    },
    roles: [
      {
        role: "coding",
        state: "running",
        slots_busy: 2,
        slots_total: 4,
        slots: { busy: 2, total: 4 },
        in_progress: ["PLAN-WID-171::T1", "PLAN-WID-171::T2"],
        queued: ["PLAN-WID-171::T3", "PLAN-COM-900::T1", "PLAN-COM-901::T1"],
        waits_for_plan: [
          { task_id: "PLAN-COM-902::T1", plan_id: "PLAN-COM-900", minutes: 4 },
        ],
        paused: [{ task_id: "PLAN-COM-800::T1", actor: "operator" }],
        dead_runs: [{ task_id: "PLAN-COM-799::T1", heartbeat_age_seconds: 950 }],
      },
      {
        role: "analysis-coordinator",
        state: "running",
        slots_busy: 1,
        slots_total: 2,
        in_progress: ["SRC-4448"],
        queued: ["SRC-4449"],
        waits_for_plan: [],
        paused: [],
        dead_runs: [],
      },
      {
        role: "delivery-coordinator",
        state: "draining",
        slots_busy: 1,
        slots_total: 1,
        in_progress: ["delivery-intake-4448"],
        queued: [],
        waits_for_plan: [
          { task_id: "PLAN-A::T1", plan_id: "PLAN-B", minutes: 2 },
          { task_id: "PLAN-C::T1", plan_id: "PLAN-B", minutes: 5 },
        ],
        paused: [],
        dead_runs: [],
      },
      {
        role: "devops",
        state: "stopped",
        slots_busy: 0,
        slots_total: 1,
        in_progress: [],
        queued: ["DEPLOY-12"],
        waits_for_plan: [],
        paused: [{ task_id: "DEPLOY-11", actor: "operator" }],
        dead_runs: [],
      },
      {
        role: "tester",
        state: "running",
        slots_busy: 1,
        slots_total: 2,
        in_progress: ["VERIFY-WID-165"],
        queued: [],
        waits_for_plan: [],
        paused: [],
        dead_runs: [{ task_id: "VERIFY-OLD-1", heartbeat_age_seconds: 720 }],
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

let container: HTMLDivElement;
let root: Root;

async function flush() {
  await act(async () => {
    await Promise.resolve();
  });
}

beforeEach(() => {
  callToolJson.mockReset();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("role queues table columns", () => {
  it("queries spec_editor_system agents_status_read and renders all six roles with live state, Busy / Total slots, queue counts, and active task IDs", async () => {
    callToolJson.mockResolvedValue(SAMPLE_AGENTS_STATUS);

    await act(async () => {
      root.render(<RoleQueuesTable />);
    });
    await flush();

    expect(callToolJson).toHaveBeenCalledTimes(1);
    expect(callToolJson).toHaveBeenCalledWith("spec_editor_system", {
      command: "agents_status_read",
    });

    const panel = container.querySelector('[data-spec-id="CON-217"][data-testid="role-queues-table"]');
    expect(panel).not.toBeNull();

    // Verify table column headers
    expect(container.querySelector('[data-testid="col-role"]')?.textContent).toBe("Role");
    expect(container.querySelector('[data-testid="col-state"]')?.textContent).toBe("State");
    expect(container.querySelector('[data-testid="col-slots"]')?.textContent).toBe("Busy / Total");
    expect(container.querySelector('[data-testid="col-queued"]')?.textContent).toBe("Queued");
    expect(container.querySelector('[data-testid="col-waiting-for-plan"]')?.textContent).toBe(
      "Waiting for Plan",
    );
    expect(container.querySelector('[data-testid="col-paused-dead"]')?.textContent).toBe(
      "Paused / Dead",
    );
    expect(container.querySelector('[data-testid="col-active-tasks"]')?.textContent).toBe(
      "Active Tasks",
    );

    // Verify canonical role ordering across all 6 required roles
    const renderedRoles = Array.from(
      container.querySelectorAll<HTMLElement>("tbody tr[data-role]"),
    ).map((tr) => tr.getAttribute("data-role"));
    expect(renderedRoles).toEqual([...ROLE_QUEUE_ROLES]);

    // Verify coding row metrics & multiple active task IDs
    const codingRow = container.querySelector('[data-testid="role-queue-row-coding"]')!;
    expect(codingRow).not.toBeNull();
    expect(codingRow.querySelector('[data-testid="role-cell-state"]')?.textContent).toBe("running");
    expect(codingRow.querySelector('[data-testid="role-cell-slots"]')?.textContent).toBe("2 / 4");
    expect(codingRow.querySelector('[data-testid="role-cell-queued"]')?.textContent).toBe("3");
    expect(
      codingRow.querySelector('[data-testid="role-cell-waiting-for-plan"]')?.textContent,
    ).toBe("1");
    expect(codingRow.querySelector('[data-testid="role-cell-paused-dead"]')?.textContent).toBe(
      "2 (1 paused, 1 dead)",
    );
    const codingTasks = Array.from(
      codingRow.querySelectorAll('[data-testid="role-active-task-id"]'),
    ).map((el) => el.textContent);
    expect(codingTasks).toEqual(["PLAN-WID-171::T1", "PLAN-WID-171::T2"]);

    // Verify delivery-coordinator draining state and waiting-for-plan count
    const deliveryRow = container.querySelector(
      '[data-testid="role-queue-row-delivery-coordinator"]',
    )!;
    expect(deliveryRow.querySelector('[data-testid="role-cell-state"]')?.textContent).toBe(
      "draining",
    );
    expect(deliveryRow.querySelector('[data-testid="role-cell-slots"]')?.textContent).toBe("1 / 1");
    expect(
      deliveryRow.querySelector('[data-testid="role-cell-waiting-for-plan"]')?.textContent,
    ).toBe("2");
    expect(deliveryRow.querySelector('[data-testid="role-cell-paused-dead"]')?.textContent).toBe(
      "0",
    );

    // Verify devops paused count and empty active tasks indicator
    const devopsRow = container.querySelector('[data-testid="role-queue-row-devops"]')!;
    expect(devopsRow.querySelector('[data-testid="role-cell-state"]')?.textContent).toBe("stopped");
    expect(devopsRow.querySelector('[data-testid="role-cell-slots"]')?.textContent).toBe("0 / 1");
    expect(devopsRow.querySelector('[data-testid="role-cell-queued"]')?.textContent).toBe("1");
    expect(devopsRow.querySelector('[data-testid="role-cell-paused-dead"]')?.textContent).toBe(
      "1 (1 paused)",
    );
    expect(devopsRow.querySelector('[data-testid="role-cell-active-tasks"]')?.textContent).toBe(
      "—",
    );

    // Verify tester dead run count
    const testerRow = container.querySelector('[data-testid="role-queue-row-tester"]')!;
    expect(testerRow.querySelector('[data-testid="role-cell-paused-dead"]')?.textContent).toBe(
      "1 (1 dead)",
    );
  });

  it("shows loading indicator while agents_status_read is pending and resolves cleanly", async () => {
    let resolveCall!: (val: unknown) => void;
    callToolJson.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveCall = resolve;
        }),
    );

    await act(async () => {
      root.render(renderRoleQueuesTable());
    });

    expect(container.querySelector('[data-spec-id="CON-217"]')).not.toBeNull();
    expect(container.querySelector(".loading-state")).not.toBeNull();
    expect(container.textContent).toContain("Loading role queues");

    await act(async () => {
      resolveCall(SAMPLE_AGENTS_STATUS);
    });
    await flush();

    expect(container.querySelector(".loading-state")).toBeNull();
    expect(container.querySelector('[data-testid="role-queues-grid"]')).not.toBeNull();
  });

  it("renders error banner on error payload or rejection and retries via Refresh", async () => {
    callToolJson.mockResolvedValueOnce({
      status: "error",
      message: "storage unavailable (project not loaded)",
    });

    await act(async () => {
      root.render(<RoleQueuesTable />);
    });
    await flush();

    expect(container.querySelector('[data-spec-id="CON-217"]')).not.toBeNull();
    expect(container.querySelector(".error-state")?.textContent).toContain(
      "storage unavailable (project not loaded)",
    );
    expect(container.querySelector('[data-testid="role-queues-grid"]')).toBeNull();

    callToolJson.mockResolvedValueOnce(SAMPLE_AGENTS_STATUS);
    const refreshBtn = container.querySelector<HTMLButtonElement>(
      '[data-testid="role-queues-refresh"]',
    )!;
    await act(async () => {
      refreshBtn.click();
    });
    await flush();

    expect(callToolJson).toHaveBeenCalledTimes(2);
    expect(container.querySelector(".error-state")).toBeNull();
    expect(container.querySelector('[data-testid="role-queues-grid"]')).not.toBeNull();
  });

  it("normalizes partial or keyed role maps while preserving all six canonical roles", () => {
    const rows = normalizeRoleQueueRows({
      agents: {
        roles: {
          coding: {
            state: "running",
            slots: { busy: 3, total: 5 },
            in_progress: [{ task_id: "TASK-1" }, "TASK-2"],
            queued: 4,
          },
        },
      },
    });

    expect(rows.map((r) => r.role)).toEqual([...ROLE_QUEUE_ROLES]);
    const coding = rows.find((r) => r.role === "coding")!;
    expect(coding.slotsBusy).toBe(3);
    expect(coding.slotsTotal).toBe(5);
    expect(coding.queuedCount).toBe(4);
    expect(coding.activeTaskIds).toEqual(["TASK-1", "TASK-2"]);

    const reengineer = rows.find((r) => r.role === "reengineer")!;
    expect(reengineer.state).toBe("stopped");
    expect(reengineer.slotsBusy).toBe(0);
    expect(reengineer.slotsTotal).toBe(0);
    expect(reengineer.activeTaskIds).toEqual([]);
  });
});
