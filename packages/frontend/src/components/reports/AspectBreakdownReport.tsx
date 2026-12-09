/**
 * AspectBreakdownReport — detail report opened from the Metrics
 * Dashboard's Aspect Breakdown card: every element grouped by aspect, with
 * its status, so the per-aspect counts always match the Elements per
 * Aspect bars (WID-009) they are opened from. Scoped by the aspect chip
 * filter (`aspectFilter`) active on SCR-006 when the report was opened.
 *
 * @implements CON-013
 */
"use client";

import { useEffect, useMemo, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementTree } from "@/mcp/elementList";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { DETAIL_REPORT_TITLES } from "@/reports/metricReportRouting";
import { DetailReportShell } from "./DetailReportShell";
import { ReportElementList, type ReportElement } from "./ReportElementList";
import { colors, font, spacing } from "@/styles/theme";

interface Props {
  onBack: () => void;
  onNavigate?: (id: string) => void;
  /** CON-013: scope to this aspect chip filter's elements; `null`/omitted
   * for every aspect. */
  aspectFilter?: string | null;
}

export function AspectBreakdownReport({ onBack, onNavigate, aspectFilter = null }: Props) {
  const mcp = useMcp();
  const [elements, setElements] = useState<ReportElement[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    // REQ-038: shared with the rest of this page load's readers.
    fetchElementTree<{ elements: ReportElement[] }>(mcp)
      .then((res) => {
        if (!cancelled) setElements(res.elements || []);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Failed to load elements");
        }
      });
    return () => {
      cancelled = true;
    };
  }, [mcp]);

  const byAspect = useMemo(() => {
    const groups = new Map<string, ReportElement[]>();
    for (const el of elements ?? []) {
      const key = el.aspect || "(no aspect)";
      if (aspectFilter && key !== aspectFilter) continue;
      const list = groups.get(key) ?? [];
      list.push(el);
      groups.set(key, list);
    }
    return Array.from(groups.entries()).sort((a, b) => a[0].localeCompare(b[0]));
  }, [elements, aspectFilter]);

  return (
    <DetailReportShell title={DETAIL_REPORT_TITLES["aspect-breakdown-report"]} onBack={onBack}>
      {error ? (
        <ErrorBanner message={error} />
      ) : elements === null ? (
        <LoadingState message="Loading aspect breakdown..." />
      ) : byAspect.length === 0 ? (
        <div style={S.empty}>No elements yet.</div>
      ) : (
        byAspect.map(([aspect, els]) => (
          <div key={aspect} style={S.group}>
            <h4 style={S.sectionTitle}>
              {aspect} ({els.length})
            </h4>
            <ReportElementList elements={els} onNavigate={onNavigate} emptyMessage="" />
          </div>
        ))
      )}
    </DetailReportShell>
  );
}

const S = {
  group: { marginBottom: spacing.lg },
  sectionTitle: {
    margin: `0 0 ${spacing.sm}px 0`,
    fontSize: font.size.md,
    color: colors.text.muted,
    textTransform: "uppercase" as const,
  },
  empty: {
    padding: spacing.xl,
    textAlign: "center" as const,
    color: colors.text.muted,
  },
} satisfies Record<string, React.CSSProperties>;
