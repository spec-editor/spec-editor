/**
 * Helpers for the `run_metrics` MCP tool result.
 *
 * `run_metrics` can legitimately return an all-zero, empty-shaped result
 * when it races another tool call (e.g. `list_all_elements`) that is still
 * warming the server's project cache — see the retry in
 * `src/pages/index.tsx`. These helpers keep the "is this actually empty or
 * just not loaded yet" decision and the display formatting in one place so
 * they can be unit-tested without touching React.
 */

export interface MetricsResult {
  total_elements: number;
  coverage_ratio: number;
  orphan_elements: number;
  cross_aspect_relationships: number;
  aspects: Record<string, number>;
}

export interface FormattedMetrics {
  /** Whether `metrics` held usable data (vs. null/absent/empty). */
  loaded: boolean;
  elements: string;
  aspects: string;
  coverage: string;
  orphans: string;
  crossLinks: string;
  /** Raw numbers for styling decisions (0 when `loaded` is false). */
  coveragePct: number;
  orphanCount: number;
}

const PLACEHOLDER = "—";

/**
 * True when a `run_metrics` result has no usable data: either the call
 * hasn't resolved yet (`null`/`undefined`), or it came back with the
 * all-zero/empty shape that indicates the project cache wasn't warm yet.
 */
export function isMetricsEmpty(
  m: MetricsResult | null | undefined,
): boolean {
  if (!m) return true;
  const hasAspects = !!m.aspects && Object.keys(m.aspects).length > 0;
  return (m.total_elements || 0) === 0 && !hasAspects;
}

/** Pure formatter: turns a metrics result (or null) into display strings. */
export function formatMetrics(
  m: MetricsResult | null | undefined,
): FormattedMetrics {
  if (isMetricsEmpty(m)) {
    return {
      loaded: false,
      elements: PLACEHOLDER,
      aspects: PLACEHOLDER,
      coverage: PLACEHOLDER,
      orphans: PLACEHOLDER,
      crossLinks: PLACEHOLDER,
      coveragePct: 0,
      orphanCount: 0,
    };
  }
  const metrics = m as MetricsResult;
  const coveragePct = Math.round((metrics.coverage_ratio || 0) * 100);
  const orphanCount = metrics.orphan_elements || 0;
  return {
    loaded: true,
    elements: String(metrics.total_elements ?? 0),
    aspects: String(Object.keys(metrics.aspects || {}).length),
    coverage: `${coveragePct}%`,
    orphans: String(orphanCount),
    crossLinks: String(metrics.cross_aspect_relationships ?? 0),
    coveragePct,
    orphanCount,
  };
}
