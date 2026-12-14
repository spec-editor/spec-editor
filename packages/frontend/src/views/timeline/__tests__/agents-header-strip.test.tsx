// @vitest-environment jsdom
/**
 * @implements WID-092
 * @implements WID-112
 * @implements CON-082
 * @implements WID-102
 * @implements WID-161
 * Agents header strip (slots per role, state line first) and the side
 * panel's pool rows; skeleton while loading, error banner on a failed read.
 */
import { act, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const answers: Record<string, () => Promise<unknown>> = {};
let mcp = { callToolJson: (name: string) => answers[name]() };
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => undefined }));

import { AgentsPipelineHeader, AgentsPipelineSide } from "../AgentsPipelineHeader";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root | undefined;

async function render(ui: ReactElement) {
  await act(async () => {
    root = createRoot(container);
    root.render(ui);
  });
}

beforeEach(() => {
  mcp = { callToolJson: (name: string) => answers[name]() };
  container = document.createElement("div");
  document.body.appendChild(container);
  answers.pipeline_status = async () => ({ engine_running: true, roles: { coder: "working" }, pool_parked: true, roles_without_account: [], stand_stale: false });
  answers.registry_get = async () => ({
    agents: [
      { role: "coder", busy: 1, total: 2, model: "claude-sonnet-5-5", account_id: "acc-a" },
      { role: "tester", busy: 0, total: 1, model: "claude-haiku-4-5", account_id: "acc-b" },
    ],
  });
  answers.pool_records_get = async () => ({
    records: [
      { account_id: "acc-a", five_hour_utilization: 0.42, seven_day_utilization: 0.1 },
      { account_id: "acc-b", five_hour_utilization: 0.9, seven_day_utilization: 0.75, disabled_until: "2026-10-09T10:00:00Z" },
    ],
  });
  answers.projection_get = async () => ({ state: { serving: "blue", revision: "rev-abc123", deployed_at: "2026-10-01T10:00:00Z", stale: false } });
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
  vi.useRealTimers();
});

describe("AgentsPipelineHeader", () => {
  it("labels a healthy engine as running in the panel too", async () => {
    answers.pipeline_status = async () => ({ engine_running: true, roles: { coder: "working" }, paused_roles: {}, pool_parked: false, roles_without_account: [], stand_stale: false });
    await render(<AgentsPipelineHeader />);
    expect(container.querySelector('[data-testid="agents-pipeline-state"]')?.textContent).toContain("Pipeline running —");
  });

  it("shows the state line first, then slots per role", async () => {
    await render(<AgentsPipelineHeader />);
    const header = container.querySelector('[data-testid="agents-pipeline-header"]')!;
    expect(header.firstElementChild?.getAttribute("data-testid")).toBe("agents-pipeline-state");
    expect(header.firstElementChild?.textContent).toBe("Pipeline attention — The account pool is parked. Free or add an account with `agents slots`.");
    const rows = container.querySelectorAll('[data-testid="pipeline-role-row"]');
    expect(rows).toHaveLength(2);
    expect(rows[0].textContent).toBe("coder: 1/2 slots");
    expect(rows[1].textContent).toContain("0/1");
    expect(header.textContent).not.toContain("acc-a");
    expect(header.textContent).not.toContain("acc-b");
  });

  it("no model name in role rows", async () => {
    const models = ["claude-sonnet-5-5", "claude-haiku-4-5"];
    const names = ["Sonnet 5.5", "Haiku 4.5"];
    answers.registry_get = async () => ({
      models: models.map((id, i) => ({ id, display_name: names[i] })),
      agents: [
        { role: "coder", busy: 1, total: 2, model: models[0] },
        { role: "tester", busy: 0, slots: 1, model: models[1] },
        { role: "reviewer", model: models[0] },
      ],
    });
    await render(<AgentsPipelineHeader />);
    const rows = Array.from(container.querySelectorAll('[data-testid="pipeline-role-row"]'), (row) => row.textContent);
    expect(rows.sort()).toEqual(["coder: 1/2 slots", "reviewer", "tester: 0/1 slots"]);
    for (const model of [...models, ...names]) {
      for (const row of rows) expect(row).not.toContain(model);
    }
  });

  it("active composed agent shown once under base role team", async () => {
    answers.registry_get = async () => ({
      memory_backend: "local",
      agents: [
        { key: "devops", role: "devops", team: "project", model: "claude-sonnet-5-5", composed: false, source_role: null },
        { key: "devops-1", role: "devops", team: "", model: "claude-sonnet-5-5", composed: true, source_role: "devops" },
      ],
    });
    await render(<AgentsPipelineHeader />);

    const groups = container.querySelectorAll('[data-testid="pipeline-team-group"]');
    expect(groups).toHaveLength(1);
    const projectGroup = container.querySelector('[data-testid="pipeline-team-group"][data-team="project"]');
    expect(projectGroup).not.toBeNull();
    expect(projectGroup?.querySelector('[data-testid="pipeline-team-label"]')?.textContent).toBe("Project team");
    expect(container.querySelector('[data-testid="pipeline-team-group"][data-team="other"]')).toBeNull();

    const rows = Array.from(projectGroup!.querySelectorAll('[data-testid="pipeline-role-row"]'));
    expect(rows).toHaveLength(2);

    const plainDevopsRows = rows.filter(
      (row) => row.getAttribute("data-composed") !== "true" && row.textContent === "devops",
    );
    expect(plainDevopsRows).toHaveLength(1);
    expect(rows[0].getAttribute("data-agent")).toBe("devops");
    expect(rows[0].textContent).toBe("devops");
    expect(rows[0].querySelector('[data-testid="pipeline-role-composed"]')).toBeNull();

    const composedRows = rows.filter((row) => row.getAttribute("data-composed") === "true");
    expect(composedRows).toHaveLength(1);
    expect(rows[1].getAttribute("data-agent")).toBe("devops-1");
    expect(rows[1].getAttribute("data-source-role")).toBe("devops");
    expect(rows[1].querySelector('[data-testid="pipeline-role-composed"]')?.textContent).toContain("composed from devops");
    expect(rows[1].textContent).toBe("devops-1 (composed from devops)");
    expect(rows[1].textContent).not.toContain("claude-sonnet-5-5");
  });

  it("shows skeleton rows while loading, not the word Loading", async () => {
    answers.registry_get = () => new Promise(() => {});
    await render(<AgentsPipelineHeader />);
    expect(container.querySelectorAll('[data-testid="pipeline-skeleton"]').length).toBeGreaterThan(0);
    expect(container.textContent).not.toContain("Loading");
  });

  it("shows the error row when the read fails", async () => {
    answers.registry_get = async () => {
      throw new Error("boom");
    };
    await render(<AgentsPipelineHeader />);
    expect(container.querySelector('[data-testid="pipeline-roles-error"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="pipeline-memory-backend"]')?.textContent).toContain("boom");
    expect(container.textContent).toContain("reload the page");
    expect(container.querySelector('[data-testid="pipeline-skeleton"]')).toBeNull();
  });

  it("explains a missing backend instead of printing a dash", async () => {
    await render(<AgentsPipelineHeader />);
    expect(container.querySelector('[data-testid="pipeline-memory-backend"]')?.textContent).toContain("did not report a memory backend");
    expect(container.textContent).toContain("Check the memory module configuration");
  });

  it("ends skeletons with a reason when health never answers, and ignores a late answer", async () => {
    vi.useFakeTimers();
    let finish!: (value: unknown) => void;
    answers.registry_get = () => new Promise((resolve) => { finish = resolve; });
    await render(<AgentsPipelineHeader />);
    await act(async () => { await vi.advanceTimersByTimeAsync(10000); });
    expect(container.querySelector('[data-testid="pipeline-skeleton"]')).toBeNull();
    expect(container.querySelector('[data-testid="pipeline-memory-backend"]')?.textContent).toContain("registry_get did not answer within 10 s");
    await act(async () => { finish({ memory_backend: "late-backend", agents: {} }); });
    expect(container.textContent).not.toContain("late-backend");
  });
});

describe("AgentsPipelineSide", () => {
  it("renders pool rows with 5 h, weekly and parked-until, and the stand block", async () => {
    await render(<AgentsPipelineSide />);
    const rows = container.querySelectorAll('[data-testid="pipeline-pool-row"]');
    expect(rows).toHaveLength(2);
    expect(rows[0].textContent).toContain("42%");
    expect(rows[0].textContent).toContain("10%");
    expect(rows[0].textContent).toContain("—");
    expect(rows[1].textContent).toContain("90%");
    expect(rows[1].textContent).toContain("75%");
    expect(rows[1].textContent).not.toMatch(/75%—$/);
    expect(container.textContent).toContain("rev-abc123");
  });

  it("shows the pool error row on a failed read while the stand still renders", async () => {
    answers.pool_records_get = async () => {
      throw new Error("boom");
    };
    await render(<AgentsPipelineSide />);
    expect(container.querySelector('[data-testid="pipeline-pool-error"]')).not.toBeNull();
    expect(container.textContent).toContain("rev-abc123");
  });
});
