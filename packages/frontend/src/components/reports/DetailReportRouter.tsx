/**
 * DetailReportRouter — dispatches a `DetailReportId` (resolved from a
 * metric card id via `reportForMetricCard`) to its report component.
 *
 * @implements CON-013
 */
"use client";

import type { DetailReportId } from "@/reports/metricReportRouting";
import { CoverageReport } from "./CoverageReport";
import { OrphanElementsReport } from "./OrphanElementsReport";
import { CrossAspectReport } from "./CrossAspectReport";
import { AspectBreakdownReport } from "./AspectBreakdownReport";

interface Props {
  reportId: DetailReportId;
  onBack: () => void;
  onNavigate?: (id: string) => void;
  /** CON-013: the aspect chip filter active on SCR-006 when the report was
   * opened; `null` scopes to every aspect. Forwarded unchanged to every
   * report so each one's data query stays consistent with the dashboard. */
  aspectFilter?: string | null;
}

export function DetailReportRouter({ reportId, onBack, onNavigate, aspectFilter = null }: Props) {
  switch (reportId) {
    case "coverage-report":
      return <CoverageReport onBack={onBack} onNavigate={onNavigate} aspectFilter={aspectFilter} />;
    case "orphan-elements-report":
      return (
        <OrphanElementsReport onBack={onBack} onNavigate={onNavigate} aspectFilter={aspectFilter} />
      );
    case "cross-aspect-report":
      return <CrossAspectReport onBack={onBack} onNavigate={onNavigate} aspectFilter={aspectFilter} />;
    case "aspect-breakdown-report":
      return (
        <AspectBreakdownReport onBack={onBack} onNavigate={onNavigate} aspectFilter={aspectFilter} />
      );
  }
}
