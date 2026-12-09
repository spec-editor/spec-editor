// @vitest-environment jsdom
/**
 * WID-067: the Workspace agents panel's reusable log — filters by agent and
 * by record level, and renders the same `AgentActivityFeed` (WID-050) the
 * Agents section uses, without a second entry-rendering implementation.
 */
import { act, type ReactElement } from "react";
import { readdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { McpProvider } from "@/mcp/McpContext";
import { AgentsLog } from "../Log";
import type { ActivityEntry } from "@/domain/agent-activity";
import type { AgentActivityStreamState } from "@/shell/agentActivityStream";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root | undefined;

function render(ui: ReactElement) {
  act(() => {
    root = createRoot(container);
    root.render(<McpProvider>{ui}</McpProvider>);
  });
}

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  window.sessionStorage.clear();
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
});

const AGENT_A: ActivityEntry[] = [
  { eventId: "a1", timestamp: "2026-01-01T00:00:00.000Z", ephemeral: false, type: "thought", text: "a thinks" },
  { eventId: "a2", timestamp: "2026-01-01T00:00:02.000Z", ephemeral: false, type: "error", message: "a errors" },
];

const AGENT_B: ActivityEntry[] = [
  { eventId: "b1", timestamp: "2026-01-01T00:00:01.000Z", ephemeral: false, type: "response", text: "b responds" },
];

const FIXTURE: AgentActivityStreamState = {
  agents: ["agent-a", "agent-b"],
  entriesByAgent: { "agent-a": AGENT_A, "agent-b": AGENT_B },
};

function useFixtureSource(): AgentActivityStreamState {
  return FIXTURE;
}

describe("AgentsLog", () => {
  it("carries the WID-067 spec id", () => {
    render(<AgentsLog useSource={useFixtureSource} />);
    expect(container.querySelector('[data-spec-id="WID-067"]')).not.toBeNull();
  });

  it("merges every agent's entries in chronological order when no agent filter is set", () => {
    render(<AgentsLog useSource={useFixtureSource} />);
    const rows = container.querySelectorAll(".activity-entry");
    expect([...rows].map((r) => r.getAttribute("data-testid"))).toEqual([
      "activity-entry-a1",
      "activity-entry-b1",
      "activity-entry-a2",
    ]);
  });

  it("filters to one agent's entries", () => {
    render(<AgentsLog useSource={useFixtureSource} initialAgentFilter="agent-b" />);
    const rows = container.querySelectorAll(".activity-entry");
    expect([...rows].map((r) => r.getAttribute("data-testid"))).toEqual(["activity-entry-b1"]);
  });

  it("filters to one record level across agents", () => {
    render(<AgentsLog useSource={useFixtureSource} initialLevelFilter="error" />);
    const rows = container.querySelectorAll(".activity-entry");
    expect([...rows].map((r) => r.getAttribute("data-testid"))).toEqual(["activity-entry-a2"]);
  });

  it("updates the filtered entries when the agent filter select changes", () => {
    render(<AgentsLog useSource={useFixtureSource} />);
    const select = container.querySelector('[data-testid="agents-log-agent-filter"]') as HTMLSelectElement;
    act(() => {
      select.value = "agent-a";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    const rows = container.querySelectorAll(".activity-entry");
    expect([...rows].map((r) => r.getAttribute("data-testid"))).toEqual([
      "activity-entry-a1",
      "activity-entry-a2",
    ]);
  });

  it("reuses AgentActivityFeed for rendering instead of a second implementation", () => {
    render(<AgentsLog useSource={useFixtureSource} />);
    expect(container.querySelector(".agent-activity-feed")).not.toBeNull();
  });

  it("shows the empty state when the filtered result has no entries", () => {
    render(<AgentsLog useSource={useFixtureSource} initialAgentFilter="agent-a" initialLevelFilter="response" />);
    expect(container.querySelector(".empty-state")).not.toBeNull();
  });
});

/**
 * WID-067: "a duplicate log implementation is not created — the existing
 * component is reused." The rendering-level test above only shows that
 * *this* `AgentsLog` instance delegates to `AgentActivityFeed`; it can't
 * catch a second, parallel implementation living elsewhere in the tree
 * (e.g. the Workspace agents panel growing its own copy instead of
 * importing this one). This scans the real frontend sources for exactly
 * that.
 */
describe("AgentsLog / AgentActivityFeed have exactly one implementation each (WID-067)", () => {
  const FRONTEND_SRC = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "..");

  /** Every .ts/.tsx under `dir`, skipping `__tests__` — mirrors
   * `__tests__/specIdMarkup.test.ts`'s `sourceFiles`. */
  function sourceFiles(dir: string): string[] {
    const out: string[] = [];
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      if (entry.name === "__tests__" || entry.name.startsWith(".")) continue;
      const path = join(dir, entry.name);
      if (entry.isDirectory()) out.push(...sourceFiles(path));
      else if (/\.tsx?$/.test(entry.name)) out.push(path);
    }
    return out;
  }

  function filesDefining(exportPattern: RegExp): string[] {
    return sourceFiles(FRONTEND_SRC).filter((file) => exportPattern.test(readFileSync(file, "utf8")));
  }

  it("only components/Agents/Log.tsx defines the AgentsLog component", () => {
    const files = filesDefining(/export function AgentsLog\b/);
    expect(files).toEqual([join(FRONTEND_SRC, "components", "Agents", "Log.tsx")]);
  });

  it("only components/AgentActivityFeed.tsx defines the AgentActivityFeed component", () => {
    const files = filesDefining(/export function AgentActivityFeed\b/);
    expect(files).toEqual([join(FRONTEND_SRC, "components", "AgentActivityFeed.tsx")]);
  });

  it("the Workspace agents panel imports AgentsLog from components/Agents/Log instead of defining its own", () => {
    const workspaceView = readFileSync(join(FRONTEND_SRC, "views", "workspace", "WorkspaceView.tsx"), "utf8");
    expect(workspaceView).toMatch(/import\s*\{\s*AgentsLog\s*\}\s*from\s*["']@\/components\/Agents\/Log["']/);
    expect(workspaceView).not.toMatch(/function AgentsLog\b/);
  });
});
