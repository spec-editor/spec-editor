/**
 * @implements CON-208
 * CoverageReport ("Traceability Matrix Report") — detail report opened
 * from the Metrics Dashboard's Coverage card: every element split into
 * covered (reviewed/tested/confirmed; tested = acceptance criteria passed, confirmed = seen working live) and uncovered, the same status test the
 * Coverage metric's `coverage_ratio` is computed from
 * (`src/mcp/metrics.py::compute_metrics`), so the report's counts always
 * match the percentage shown on the card. Scoped by the aspect chip filter
 * (`aspectFilter`) active on SCR-006 when the report was opened.
 *
 * It also carries the four model/code divergence sections of
 * `spec-editor coverage` (same data, `coverage_divergence` tool).
 *
 * REQ-104: the covered/uncovered rows render as soon as the element list
 * arrives; `coverage_divergence` loads lazily below them, and its wait is
 * bounded with a retry (CON-020). No extra metrics call is made.
 *
 * @implements CON-013
 * @implements REQ-104
 * @implements CON-020
 * @implements COM-648
 * @implements MOD-007.render_coverage_report
 */
"use client";

import { useEffect, useMemo, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementTree } from "@/mcp/elementList";
import { LoadingState, ErrorBanner } from "@/components/ui";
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

interface Divergence {
  dead_paths: Record<string, string[]>;
  confirmed_without_implements: string[];
  dangling_implements: string[];
  implements_share: Record<string, [number, number]>;
}

const COVERED_STATUSES = new Set(["reviewed", "tested", "confirmed"]);

export function CoverageReport({ onBack, onNavigate, aspectFilter = null }: Props) {
  const mcp = useMcp();
  const [elements, setElements] = useState<ReportElement[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [divergence, setDivergence] = useState<Divergence | null>(null);
  const [divError, setDivError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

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

  useEffect(() => {
    let cancelled = false;
    setDivergence(null);
    setDivError(null);
    mcp
      .callToolJson<Divergence>("coverage_divergence", {})
      .then((res) => {
        if (!cancelled) setDivergence(res);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setDivError(err instanceof Error ? err.message : "Failed to load divergence");
        }
      });
    return () => {
      cancelled = true;
    };
  }, [mcp, attempt]);

  const { covered, uncovered } = useMemo(() => {
    const all = (elements ?? []).filter((e) => !aspectFilter || e.aspect === aspectFilter);
    return {
      covered: all.filter((e) => COVERED_STATUSES.has(e.status || "")),
      uncovered: all.filter((e) => !COVERED_STATUSES.has(e.status || "")),
    };
  }, [elements, aspectFilter]);

  const byId = useMemo(
    () => new Map((elements ?? []).map((e) => [e.id, e])),
    [elements],
  );
  const toList = (ids: string[]): ReportElement[] =>
    ids.map((id) => byId.get(id) ?? { id });

  return (
    <DetailReportShell title="Traceability Matrix Report" onBack={onBack}>
      {error ? (
        <ErrorBanner message={error} />
      ) : elements === null ? (
        <LoadingState
          message="Loading coverage data..."
          source="element list"
          onRetry={() => window.location.reload()}
        />
      ) : (
        <>
          <p data-testid="coverage-status-legend">
            Tested means acceptance criteria passed; confirmed means seen working live.
          </p>
          <h4 style={S.sectionTitle}>Uncovered ({uncovered.length})</h4>
          <ReportElementList
            elements={uncovered}
            onNavigate={onNavigate}
            emptyMessage="Every element is reviewed, tested or confirmed."
          />
          <h4 style={S.sectionTitle}>Covered ({covered.length})</h4>
          <ReportElementList
            elements={covered}
            onNavigate={onNavigate}
            emptyMessage="No reviewed, tested or confirmed elements yet."
          />
          {divError ? (
            <ErrorBanner message={divError} onRetry={() => setAttempt((n) => n + 1)} />
          ) : divergence === null ? (
            <LoadingState
              message="Loading divergence..."
              source="coverage_divergence"
              onRetry={() => setAttempt((n) => n + 1)}
            />
          ) : (
            <>
          <h4 style={S.sectionTitle}>
            Elements referencing missing files ({Object.keys(divergence.dead_paths).length})
          </h4>
          <ReportElementList
            elements={toList(Object.keys(divergence.dead_paths))}
            onNavigate={onNavigate}
            emptyMessage="No element references a missing file."
          />
          <h4 style={S.sectionTitle}>
            Tested and confirmed without @implements ({divergence.confirmed_without_implements.length})
          </h4>
          <ReportElementList
            elements={toList(divergence.confirmed_without_implements)}
            onNavigate={onNavigate}
            emptyMessage="Every tested or confirmed element has @implements."
          />
          <h4 style={S.sectionTitle}>
            Dangling @implements ({divergence.dangling_implements.length})
          </h4>
          <ReportElementList
            elements={toList(divergence.dangling_implements)}
            onNavigate={onNavigate}
            emptyMessage="No @implements points at a missing element."
          />
          <h4 style={S.sectionTitle}>Files with @implements by directory</h4>
          <ul>
            {Object.entries(divergence.implements_share).map(([dir, [withImpl, total]]) => (
              <li key={dir}>
                {dir}: {withImpl}/{total}
              </li>
            ))}
          </ul>
            </>
          )}
        </>
      )}
    </DetailReportShell>
  );
}

const S = {
  sectionTitle: {
    margin: `${spacing.lg}px 0 ${spacing.sm}px 0`,
    fontSize: font.size.md,
    color: colors.text.muted,
    textTransform: "uppercase" as const,
  },
} satisfies Record<string, React.CSSProperties>;
