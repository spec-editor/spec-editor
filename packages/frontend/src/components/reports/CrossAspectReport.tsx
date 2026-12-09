/**
 * CrossAspectReport ("Cross-Aspect Relationship Matrix Report") — detail report
 * opened from the Metrics Dashboard's Cross-Aspect Relationships card: the
 * list of relationships whose target element belongs to a different aspect
 * than its source, the same test `compute_metrics` uses for the
 * `cross_aspect_relationships` count (`src/mcp/metrics.py`). Scoped to links
 * touching the aspect chip filter (`aspectFilter`) active on SCR-006 when
 * the report was opened.
 *
 * @implements CON-013
 */
"use client";

import { useEffect, useMemo, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementList } from "@/mcp/elementList";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { DETAIL_REPORT_TITLES } from "@/reports/metricReportRouting";
import { DetailReportShell } from "./DetailReportShell";
import { colors, font, radii, spacing } from "@/styles/theme";

interface RawElement {
  id: string;
  title?: string;
  aspect: string;
  relationships?: Record<string, { role: string; target: string }[]>;
}

interface CrossAspectLink {
  sourceId: string;
  sourceTitle?: string;
  sourceAspect: string;
  role: string;
  targetId: string;
  targetTitle?: string;
  targetAspect: string;
}

interface Props {
  onBack: () => void;
  onNavigate?: (id: string) => void;
  /** CON-013: scope to links touching this aspect chip filter; `null`/omitted
   * for every aspect. */
  aspectFilter?: string | null;
}

export function CrossAspectReport({ onBack, onNavigate, aspectFilter = null }: Props) {
  const mcp = useMcp();
  const [elements, setElements] = useState<RawElement[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    // REQ-038: shared with the rest of this page load's readers.
    fetchElementList<{ elements: RawElement[] }>(mcp)
      .then((res) => {
        if (!cancelled) setElements(res.elements || []);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Failed to load relationships");
        }
      });
    return () => {
      cancelled = true;
    };
  }, [mcp]);

  const links = useMemo<CrossAspectLink[]>(() => {
    if (!elements) return [];
    const byId = new Map(elements.map((e) => [e.id, e]));
    const out: CrossAspectLink[] = [];
    for (const source of elements) {
      for (const entries of Object.values(source.relationships || {})) {
        for (const entry of entries) {
          const target = byId.get(entry.target);
          if (!target || target.aspect === source.aspect) continue;
          if (aspectFilter && source.aspect !== aspectFilter && target.aspect !== aspectFilter) continue;
          out.push({
            sourceId: source.id,
            sourceTitle: source.title,
            sourceAspect: source.aspect,
            role: entry.role,
            targetId: target.id,
            targetTitle: target.title,
            targetAspect: target.aspect,
          });
        }
      }
    }
    return out;
  }, [elements, aspectFilter]);

  return (
    <DetailReportShell title={DETAIL_REPORT_TITLES["cross-aspect-report"]} onBack={onBack}>
      {error ? (
        <ErrorBanner message={error} />
      ) : elements === null ? (
        <LoadingState message="Loading cross-aspect relationships..." />
      ) : links.length === 0 ? (
        <div style={S.empty}>No cross-aspect relationships.</div>
      ) : (
        <div style={S.list} data-testid="report-element-list">
          {links.map((link, i) => (
            <div key={i} style={S.row}>
              <button
                type="button"
                style={S.endpoint}
                onClick={onNavigate ? () => onNavigate(link.sourceId) : undefined}
                data-testid={`report-row-${link.sourceId}`}
              >
                <span style={S.id}>{link.sourceId}</span>
                <span style={S.tag}>{link.sourceAspect}</span>
              </button>
              <span style={S.role}>— {link.role} →</span>
              <button
                type="button"
                style={S.endpoint}
                onClick={onNavigate ? () => onNavigate(link.targetId) : undefined}
                data-testid={`report-row-${link.targetId}`}
              >
                <span style={S.id}>{link.targetId}</span>
                <span style={S.tag}>{link.targetAspect}</span>
              </button>
            </div>
          ))}
        </div>
      )}
    </DetailReportShell>
  );
}

const S = {
  list: { display: "flex", flexDirection: "column" as const, gap: spacing.xs },
  row: {
    display: "flex",
    alignItems: "center",
    gap: spacing.md,
    padding: `${spacing.sm}px ${spacing.md}px`,
    background: "rgba(255,255,255,0.03)",
    borderRadius: radii.md,
  },
  endpoint: {
    display: "flex",
    alignItems: "center",
    gap: spacing.sm,
    background: "none",
    border: "none",
    padding: 0,
    cursor: "pointer",
    fontFamily: "inherit",
    color: colors.text.primary,
  },
  id: { fontFamily: font.mono, fontSize: font.size.md, color: colors.accent.primary },
  role: { fontSize: font.size.sm, color: colors.text.muted },
  tag: {
    fontSize: font.size.sm,
    color: colors.text.muted,
    padding: `2px ${spacing.sm}px`,
    background: colors.bg.input,
    borderRadius: radii.sm,
  },
  empty: {
    padding: spacing.xl,
    textAlign: "center" as const,
    color: colors.text.muted,
  },
} satisfies Record<string, React.CSSProperties>;
