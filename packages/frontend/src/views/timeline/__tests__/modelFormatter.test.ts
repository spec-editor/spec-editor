// @vitest-environment jsdom
/** @implements WID-140 — registry formatting and the views that display models. */
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it, vi } from "vitest";
import { REGISTRY_JOURNAL_KINDS, useTool } from "@/components/AppBar/pipelineData";
import { AgentInspectorStatus } from "@/components/AgentInspectorStatus";
import { LlmRuns } from "@/components/Agents/LlmRuns";
import { PoolIndicator } from "@/components/PoolIndicator";
import { buildAgentsTimeline, buildRunDetails, useRunDetails } from "../agentsTimelineData";
import { TimelineCapsules } from "../TimelineCapsules";
import { TimelineDetailsCard } from "../TimelineDetailsCard";
import { TimelineDetailsPanel } from "../TimelineDetailsPanel";
import { TimelineRunDetails } from "../TimelineRunDetails";
import { createModelFormatter, useModelFormatter, type ModelFormatter } from "../modelFormatter";
import { createScaleMapping } from "../scaleMapping";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const mcp = vi.hoisted(() => ({ callToolJson: vi.fn() }));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp, useOptionalMcp: () => mcp }));

vi.mock("@/components/AppBar/pipelineData", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/components/AppBar/pipelineData")>(),
  useTool: vi.fn(),
}));

vi.mock("../agentsTimelineData", async (importOriginal) => ({
  ...await importOriginal<typeof import("../agentsTimelineData")>(),
  useRunDetails: vi.fn(),
  useRunTranscript: () => ({ records: null, error: null }),
}));

const registry = [
  { id: "claude-sonnet-5-5", display_name: "Sonnet 5.5", aliases: ["sonnet", "sonnet-5.5"] },
  { id: "claude-haiku-5-5", display_name: "Haiku 5.5" },
];

describe("model formatter", () => {
  const format = createModelFormatter(registry);

  /** @implements CON-213 */
  it("equal model lists give the same formatter", () => {
    const seen: ModelFormatter[] = [];
    function Probe() {
      seen.push(useModelFormatter());
      return null;
    }
    const root = createRoot(document.createElement("div"));
    const renderWith = (models: unknown) => {
      vi.mocked(useTool).mockReturnValue({ state: "ok", data: { models } });
      act(() => root.render(createElement(Probe)));
      return seen[seen.length - 1];
    };
    try {
      const first = renderWith(structuredClone(registry));
      expect(renderWith(structuredClone(registry))).toBe(first);
      const renamed = renderWith([{ ...registry[0], display_name: "Renamed" }, registry[1]]);
      expect(renamed).not.toBe(first);
      expect(renamed("sonnet")).toBe("Renamed");
    } finally {
      act(() => root.unmount());
    }
  });

  it("maps the canonical id and its aliases to one display name", () => {
    expect(format("claude-sonnet-5-5")).toBe("Sonnet 5.5");
    expect(format("sonnet")).toBe("Sonnet 5.5");
    expect(format("sonnet-5.5")).toBe("Sonnet 5.5");
  });

  it("shows a model unknown to the registry by its raw id", () => {
    expect(format("mystery-model")).toBe("mystery-model");
    expect(createModelFormatter(undefined)("sonnet")).toBe("sonnet");
  });

  it("gives canonical ids priority over a colliding alias", () => {
    const format = createModelFormatter([
      { id: "first", display_name: "First", aliases: ["second"] },
      { id: "second", display_name: "Second" },
    ]);
    expect(format("second")).toBe("Second");
  });

  it("reads canonical, raw and alias names from the real registry API", () => {
    // Keep filesystem paths out of Vite's browser asset URL transformation.
    const projectRoot = resolve(dirname(fileURLToPath(import.meta.url)), "../../../../../..");
    const venvPython = `${projectRoot}/.venv/bin/python`;
    const pythonBin = existsSync(venvPython) ? venvPython : "python3";
    const { status, stdout, stderr, error } = spawnSync(pythonBin, ["-c", `
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from src.mcp.registry_tools import registry_get

with TemporaryDirectory() as directory:
    project = Path(directory)
    config_dir = project / "config"
    config_dir.mkdir()
    registry = config_dir / "llm.models.yaml"
    registry.write_text('''version: 1
providers: [provider-alpha]
models:
  - id: canonical-model
    provider: provider-alpha
    model: raw-model
    display_name: Registry display name
    aliases: [tier-name]
    price: {input_per_m: 2, output_per_m: 10, cache_read_per_m: 0.5, cache_write_per_m: 3}
    efforts: {high: 1}
    vision: true
    max_cost_usd: 1
''')
    config = SimpleNamespace(agents={})
    with patch("src.mcp.registry_tools.AgentRegistry.load", return_value=SimpleNamespace(config=config)), patch("src.modules.resolve_module_choice", return_value="file"):
        first = registry_get(project, fields="timeline")
        registry.write_text(registry.read_text().replace("Registry display name", "Updated display name"))
        updated = registry_get(project, fields="timeline")
        registry.unlink()
        missing = registry_get(project, fields="timeline")
    print(json.dumps([first, updated, missing]))
`], { cwd: projectRoot, encoding: "utf8", timeout: 15_000 });
    expect(status, `${error ?? ""}\n${stderr}`).toBe(0);
    const [first, updated, missing] = JSON.parse(stdout);
    for (const raw of ["canonical-model", "raw-model", "tier-name", "provider-alpha/raw-model"]) {
      expect(createModelFormatter(first.models)(raw)).toBe("Registry display name");
      expect(createModelFormatter(updated.models)(raw)).toBe("Updated display name");
      expect(createModelFormatter(missing.models)(raw)).toBe(raw);
    }
  }, 20_000);

  it.each([
    ["claude-sonnet-5-5", "Registry-defined display name"],
    ["sonnet", "Registry-defined display name"],
    ["sonnet-5.5", "Registry-defined display name"],
    ["mystery-model", "mystery-model"],
  ])("timeline views format %s using the shared registry formatter", (model, expected) => {
    vi.mocked(useTool).mockReturnValue({
      state: "ok",
      data: {
        models: [{ ...registry[0], display_name: "Registry-defined display name" }, registry[1]],
      },
    });
    const events = [
      { ts: "2026-11-04T00:00:00Z", kind: "run/start", run_id: "run-1", payload: { label: "Task", model } },
      { ts: "2026-11-04T00:00:01Z", kind: "run/start", run_id: "child-1", parent_run_id: "run-1", payload: { model } },
      { ts: "2026-11-04T00:00:02Z", kind: "llm/call-finished", run_id: "run-1", payload: { model, cost_usd: 0.1 } },
    ];
    vi.mocked(useRunDetails).mockImplementation((_, formatModel) => ({
      details: buildRunDetails(events, formatModel), error: null,
    }));
    const now = Date.parse("2026-11-04T00:00:10Z");
    const timeline = buildAgentsTimeline({ events, windowStart: now - 10_000, now });
    const details = { id: "run-1", what: "run-1", model };
    const views = [
      ["capsules", createElement(TimelineCapsules, {
        scale: createScaleMapping(now - 10_000, now, 1000), agentRuns: timeline.agentRuns,
      })],
      ["hover card", createElement(TimelineDetailsCard, { hover: { details, x: 0, y: 0 } })],
      ["pinned panel", createElement(TimelineDetailsPanel, { details, onClose: () => {} })],
      ["run details", createElement(TimelineRunDetails, { runId: details.id })],
      ["inspector", createElement(AgentInspectorStatus, { record: {
        agentId: "coder", sessionId: "session-1", state: "complete", startedAt: events[0].ts,
        notResponding: false, activeModel: model,
        solvedStep: { model, effort: "high", attempt: 2 },
        failedSteps: [{ model, effort: "low", attempt: 1, reason: "Validation" }],
      } })],
    ] as const;

    for (const [name, view] of views) {
      vi.mocked(useTool).mockClear();
      const html = renderToStaticMarkup(view);
      expect(html, name).toContain(expected);
      if (model !== expected) expect(html, name).not.toContain(model);
      expect(useTool, name).toHaveBeenCalledWith("registry_get", { fields: "timeline" }, true, 0, REGISTRY_JOURNAL_KINDS);
    }
  });

  it.each([
    ["claude-sonnet-5-5", "Sonnet 5.5"],
    ["sonnet", "Sonnet 5.5"],
    ["sonnet-5.5", "Sonnet 5.5"],
    ["mystery-model", "mystery-model"],
  ])("run and pool views format %s after loading data", async (model, expected) => {
    vi.mocked(useTool).mockReturnValue({ state: "ok", data: { models: registry } });
    mcp.callToolJson.mockImplementation(async (name) => name === "pool_records_get" ? {
      active: [{ role: "coder", provider: "provider-alpha", account_id: "account-1", model }],
      waiting: [
        { provider: "provider-alpha", account_id: "account-2", model, state: "parked" },
        { provider: "provider-alpha", account_id: "account-3", model, state: "unusable" },
      ],
    } : { llm_runs: [{ run_id: "run-1", role: "coder", model, attempt: 1, attempts: 1, validation_errors: false, cost: 0 }] });
    const container = document.createElement("div");
    const root = createRoot(container);
    try {
      await act(async () => root.render(createElement("div", {},
        createElement(LlmRuns, { agent: "coder" }), createElement(PoolIndicator, {}),
      )));
      for (const selector of ["llm-run-row", "pool-active", "pool-limited", "pool-broken"]) {
        const content = container.querySelector(`[data-testid="${selector}"]`)?.textContent;
        expect(content, selector).toContain(expected);
        if (model !== expected) expect(content, selector).not.toContain(model);
      }
    } finally {
      act(() => root.unmount());
    }
  });
});
