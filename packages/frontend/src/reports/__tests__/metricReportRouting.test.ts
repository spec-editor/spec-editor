/**
 * CON-013: the Metrics Dashboard's four metric cards each map to exactly
 * one detail report, and no report is the target of two cards.
 *
 * @implements CON-013
 */
import { describe, expect, it } from "vitest";
import {
  DETAIL_REPORT_TITLES,
  METRIC_CARD_REPORT_ROUTES,
  reportForMetricCard,
  type MetricCardId,
} from "../metricReportRouting";

const ALL_CARD_IDS: MetricCardId[] = [
  "coverage",
  "orphan-elements",
  "cross-aspect-relationships",
  "aspect-breakdown",
];

describe("metricReportRouting — CON-013: one-to-one card -> report mapping", () => {
  it("routes each of the four cards to its own report", () => {
    expect(reportForMetricCard("coverage")).toBe("coverage-report");
    expect(reportForMetricCard("orphan-elements")).toBe("orphan-elements-report");
    expect(reportForMetricCard("cross-aspect-relationships")).toBe("cross-aspect-report");
    expect(reportForMetricCard("aspect-breakdown")).toBe("aspect-breakdown-report");
  });

  it("has exactly the four cards in the routing table, each mapped to a distinct report", () => {
    expect(Object.keys(METRIC_CARD_REPORT_ROUTES).sort()).toEqual([...ALL_CARD_IDS].sort());

    const reportIds = ALL_CARD_IDS.map((id) => reportForMetricCard(id));
    expect(new Set(reportIds).size).toBe(ALL_CARD_IDS.length);
  });

  it("gives every report a distinct, non-empty title to identify it in the UI", () => {
    const reportIds = ALL_CARD_IDS.map((id) => reportForMetricCard(id));
    const titles = reportIds.map((id) => DETAIL_REPORT_TITLES[id]);

    expect(titles.every((t) => typeof t === "string" && t.length > 0)).toBe(true);
    expect(new Set(titles).size).toBe(titles.length);
  });
});
