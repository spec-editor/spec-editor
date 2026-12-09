/**
 * COM-007 / SCR-008 — validation and metrics are dashboard content, not a
 * bottom panel. Source-level checks on pages/index.tsx and the design × text
 * dashboard (views/element/AspectDashboard.tsx).
 *
 * @implements COM-007
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const index = readFileSync(resolve(__dirname, "../../pages/index.tsx"), "utf8");
const dashboard = readFileSync(resolve(__dirname, "../../views/element/AspectDashboard.tsx"), "utf8");
const panel = readFileSync(resolve(__dirname, "../../components/ValidationPanel.tsx"), "utf8");

describe("@dashboard-validation-run", () => {
  it("renders validation and metrics only from the design × text dashboard, never from the page", () => {
    expect(index).not.toContain("bottom-panel");
    expect(index).not.toContain("ValidationPanel");
    const dash = index.slice(index.indexOf('data-testid="view-diagram"'));
    expect(dash.indexOf("<AspectDashboard")).toBeGreaterThan(-1);
    expect(dashboard).toContain("<ValidationPanel onNavigate={onSelectElement}");
  });

  it("calls the validate tool only from the button handler", () => {
    expect(panel.match(new RegExp(`"run_${"validate"}"`, "g"))).toHaveLength(1);
    expect(panel).toContain("handleValidateClick");
  });
});

describe("@dashboard-metric-report", () => {
  it("routes metric cards to reports and heat-map cells to the filtered tree", () => {
    expect(index).toContain("onOpenReport={handleOpenReport}");
    expect(index).toContain("onNavigateToUncovered={handleNavigateToUncovered}");
    expect(index).toContain("<DetailReportRouter");
  });
});
