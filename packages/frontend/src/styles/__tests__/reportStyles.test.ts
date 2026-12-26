/** @implements COM-014 @implements CON-033 @implements CON-033.render_spec_summary_table — report shared table style: one table style, theme tokens only, and Spec summary table nowrap/min-width rules. */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const css = readFileSync(join(__dirname, "..", "globals.css"), "utf8");
const srcDir = join(__dirname, "..", "..");

describe("report shared table style", () => {
  it("defines the shared set", () => {
    for (const c of [".report-section-title", ".report-table", ".report-controls", ".report-button", ".report-count", ".report-empty", ".report-error", ".report-summary", ".report-chip"]) {
      expect(css).toContain(c);
    }
  });
  it("has no separate table styles left", () => {
    for (const c of ["trace-report-table", "observability-table ", "runs-diff-table", "diff-delta-table {", "bp-kv-table", "bp-candidates-table", "element-design-text-kv"]) {
      expect(css).not.toContain(c);
    }
  });
  it("uses theme tokens only inside the shared block", () => {
    const block = css.slice(css.indexOf(".report-section-title"), css.indexOf(".report-chip button:hover"));
    expect(block).not.toMatch(/#[0-9a-f]{3,6}\b|rgba?\(/i);
  });
  it("report views carry no inline table style", () => {
    for (const f of ["views/TraceReport.tsx", "views/element/ElementDesignText.tsx", "components/breakpoints/RemovedBreakpointPanel.tsx", "views/runs/ReplayRunsGroup.tsx", "views/element/AspectDashboard.tsx"]) {
      expect(readFileSync(join(srcDir, f), "utf8")).toMatch(/<table[^>]*className="report-table"/);
    }
  });
  it("no report view styles its table, rows or cells inline", () => {
    for (const f of ["views/TraceReport.tsx", "views/element/ElementDesignText.tsx", "components/breakpoints/RemovedBreakpointPanel.tsx", "views/runs/ReplayRunsGroup.tsx", "views/element/AspectDashboard.tsx"]) {
      expect(readFileSync(join(srcDir, f), "utf8")).not.toMatch(/<(?:table|thead|tbody|tr|th|td)\b[^>]*\bstyle=/);
    }
  });
  // @implements CON-033 @implements CON-033.render_spec_summary_table
  it("Spec summary table sets nowrap, normal overflow-wrap and minimum widths for headers and aspect column without inline table styles", () => {
    const baseAnywhereIdx = css.indexOf(".report-table td, .report-table th");
    expect(baseAnywhereIdx).toBeGreaterThan(-1);

    const tableRule = /:is\(\[data-testid="model-dashboard"\],\s*\[data-testid="aspect-dashboard"\]\)\s*>\s*\.report-table\s*\{([^}]*)\}/.exec(css);
    expect(tableRule, "Spec summary table min-width rule").not.toBeNull();
    expect(tableRule![1]).toMatch(/min-width:\s*max-content\b/);

    const headerRule = /:is\(\[data-testid="model-dashboard"\],\s*\[data-testid="aspect-dashboard"\]\)\s*>\s*\.report-table\s+thead\s+th\s*\{([^}]*)\}/.exec(css);
    expect(headerRule, "Spec summary table header rule").not.toBeNull();
    expect(headerRule!.index).toBeGreaterThan(baseAnywhereIdx);
    expect(headerRule![1]).toMatch(/white-space:\s*nowrap\b/);
    expect(headerRule![1]).toMatch(/overflow-wrap:\s*normal\b/);
    expect(headerRule![1]).toMatch(/min-width:\s*[1-9]\d*(?:\.\d+)?(?:px|rem|ch)\b/);

    const aspectColRule = /:is\(\[data-testid="model-dashboard"\],\s*\[data-testid="aspect-dashboard"\]\)\s*>\s*\.report-table\s+tbody\s+td:first-child\s*\{([^}]*)\}/.exec(css);
    expect(aspectColRule, "Spec summary table aspect column rule").not.toBeNull();
    expect(aspectColRule!.index).toBeGreaterThan(baseAnywhereIdx);
    expect(aspectColRule![1]).toMatch(/white-space:\s*nowrap\b/);
    expect(aspectColRule![1]).toMatch(/overflow-wrap:\s*normal\b/);
    expect(aspectColRule![1]).toMatch(/min-width:\s*[1-9]\d*(?:\.\d+)?(?:px|rem|ch)\b/);

    const dashboardSrc = readFileSync(join(srcDir, "views/element/AspectDashboard.tsx"), "utf8");
    expect(dashboardSrc).toMatch(/data-testid=\{aspect \? "aspect-dashboard" : "model-dashboard"\}/);
    expect(dashboardSrc).toMatch(/<table className="report-table">/);
    expect(dashboardSrc).not.toMatch(/<(?:table|thead|tbody|tr|th|td)\b[^>]*\bstyle=/);
  });
});
