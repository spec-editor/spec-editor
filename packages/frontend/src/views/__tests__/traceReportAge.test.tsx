// @vitest-environment jsdom
/** @implements CON-119 — Age comes from list_all_elements.file_modified, never a journal query per element. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TraceReport } from "../TraceReport";
import { reportAge } from "../traceReportData";
import type { ElementSummary } from "@/graph/types";

const { mcp } = vi.hoisted(() => ({ mcp: { callToolJson: vi.fn() } }));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));

const COUNT = 4624;
const HOUR = 3_600_000;
let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  mcp.callToolJson.mockReset();
  mcp.callToolJson.mockImplementation(async (name: string, args: { element_ids?: string[] }) => {
    if (name === "element_attributes") return { attributes: Object.fromEntries((args.element_ids ?? []).map((id) => [id, {}])) };
    if (name === "journal_query") return { events: [] };
    throw new Error(`Unexpected tool ${name}`);
  });
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe("Trace report Age", () => {
  it("with 4624 elements every Age cell shows file_modified and journal_query carries no per-element ids", async () => {
    // Half an hour past each whole hour, so the shown hour cannot roll over while the test runs.
    const now = Date.now();
    const elements: ElementSummary[] = Array.from({ length: COUNT }, (_, i) => ({
      id: `MOD-${i + 1}`,
      aspect: "modules",
      element_type: "module",
      title: `Module ${i + 1}`,
      status: "confirmed",
      parent: null,
      children: [],
      relationships: {},
      derived_from: [],
      tags: [],
      file_modified: new Date(now - ((i % 20) + 1) * HOUR - HOUR / 2).toISOString(),
    }));

    await act(async () => root.render(<TraceReport elements={elements} selectedId={null} onSelect={() => {}} />));

    const rows = container.querySelectorAll('[data-testid="trace-report-row"]');
    expect(rows).toHaveLength(COUNT);
    const byId = new Map(elements.map((e) => [e.id, e.file_modified!]));
    for (const row of rows) {
      const modified = byId.get(row.getAttribute("data-element-id")!)!;
      const age = row.querySelectorAll("td")[8];
      expect(age.getAttribute("title")).toBe(`Last element change: ${modified}`);
      expect(age.textContent).toBe(reportAge(modified));
    }

    const journalCalls = mcp.callToolJson.mock.calls.filter(([name]) => name === "journal_query");
    for (const [, args] of journalCalls) {
      expect(args ?? {}).not.toHaveProperty("element");
      expect(args ?? {}).not.toHaveProperty("elements");
      expect(args ?? {}).not.toHaveProperty("element_ids");
    }
    // Report-wide reads only, independent of how many elements the report shows.
    expect(mcp.callToolJson.mock.calls.length).toBeLessThanOrEqual(3);
  }, 120_000);
});
