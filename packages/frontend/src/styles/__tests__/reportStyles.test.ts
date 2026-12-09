/** @implements COM-014 — report shared table style: one table style, theme tokens only. */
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
});
