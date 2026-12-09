/**
 * Metric card -> detail report routing table.
 *
 * @implements CON-013 — the one-to-one mapping from each of the Metrics
 * Dashboard's four metric card ids to its detail report: no card maps to
 * two reports, no report is the target of two cards. Kept as one
 * declarative table so adding/renaming a report never requires touching
 * navigation logic elsewhere.
 */

export type MetricCardId =
  | "coverage"
  | "orphan-elements"
  | "cross-aspect-relationships"
  | "aspect-breakdown";

export type DetailReportId =
  | "coverage-report"
  | "orphan-elements-report"
  | "cross-aspect-report"
  | "aspect-breakdown-report";

export const METRIC_CARD_REPORT_ROUTES: Readonly<Record<MetricCardId, DetailReportId>> = {
  coverage: "coverage-report",
  "orphan-elements": "orphan-elements-report",
  "cross-aspect-relationships": "cross-aspect-report",
  "aspect-breakdown": "aspect-breakdown-report",
};

/** The report's display title — CON-013: "the opened report is identified
 * in the UI by its report title so the user can tell which report was
 * opened." */
export const DETAIL_REPORT_TITLES: Readonly<Record<DetailReportId, string>> = {
  "coverage-report": "Traceability Matrix Report",
  "orphan-elements-report": "Orphan Elements Report",
  "cross-aspect-report": "Cross-Aspect Relationship Matrix Report",
  "aspect-breakdown-report": "Aspect Breakdown Report",
};

export function reportForMetricCard(cardId: MetricCardId): DetailReportId {
  return METRIC_CARD_REPORT_ROUTES[cardId];
}

/**
 * The stable DOM id each metric card carries on the Metrics Dashboard.
 *
 * @implements CON-014 — "keyboard focus placed back on the metric card that
 * was activated". The card the shell has to focus on return is identified by
 * its `MetricCardId`, so the id it renders with has to be derived from that
 * same value in exactly one place; the dashboard writes it, and anything
 * that needs to address a card from outside React (webview scripts, e2e)
 * reads it, without re-deriving a per-card string of its own.
 */
export const METRIC_CARD_DOM_IDS: Readonly<Record<MetricCardId, string>> = {
  coverage: "metric-card-coverage",
  "orphan-elements": "metric-card-orphan-elements",
  "cross-aspect-relationships": "metric-card-cross-aspect-relationships",
  "aspect-breakdown": "metric-card-aspect-breakdown",
};

export function metricCardDomId(cardId: MetricCardId): string {
  return METRIC_CARD_DOM_IDS[cardId];
}
