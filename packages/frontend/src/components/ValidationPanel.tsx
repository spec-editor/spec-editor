/**
 * ValidationPanel — specification validation + metrics dashboard.
 *
 * @implements COM-007 — rendered as dashboard content (design × text), never
 * as a bottom panel.
 *
 * @implements WID-058 — the panel's own "Validate" button is the only
 * place in the UI that calls the validate tool: no fetch on mount, no
 * re-run triggered by selection/filter changes. Before the button has
 * ever been clicked the panel shows a neutral "not run yet" state instead
 * of a result. Metrics are unrelated to that rule, but are loaded just as
 * lazily — see REQ-039 below.
 *
 * An optional `onNavigate` prop — when passed, each issue's element-id
 * badge becomes clickable, calling `onNavigate(elementId)` (e.g. to open
 * that element's detail). Omit `onNavigate` to keep the badge as plain text.
 *
 * @implements WID-059 — an issue's id only becomes that clickable link when
 * it resolves against the current model (`resolveValidationIssueElementIds`,
 * see `validationIssueResolution.ts`); an id the model doesn't have renders
 * as plain text instead of a dead link.
 *
 * @implements SCR-008 — metrics (the Metrics tab, its cards and the aspect
 * breakdown) all come from the single shared `useMetrics` hook, which owns
 * the one `run_metrics` call per specification load; this component holds
 * no `run_metrics` call or metrics-loading state of its own.
 *
 * @implements REQ-039 — that shared hook is asked for data only while the
 * Metrics tab is in front (`useMetrics(mcp, activeTab === "metrics")`), so
 * mounting this panel on the Issues tab — what every diagram and pipeline
 * page load does — issues no `run_metrics` call; the call starts when the
 * user opens the Metrics tab, and its loading/error state lives inside that
 * tab instead of gating the whole panel.
 *
 * @implements WID-032 — every metric box this dashboard renders that has a
 * detail report behind it (Coverage, Orphans, Cross-Aspect Links and the
 * Elements per Aspect breakdown) is an activatable navigation element, not
 * static text: `role="button"`, `tabIndex=0`, an `aria-label` carrying the
 * metric's title *and* its current value, activation on click, on Enter and
 * on Space (`preventDefault` so Space doesn't scroll the page), a pointer
 * cursor and a visible hover style plus `:focus-visible` outline
 * (`.validation-metric-card-clickable` in globals.css). The value itself
 * stays on the card unchanged. Total Elements and Aspects have no report of
 * their own, so they stay plain non-interactive numbers.
 *
 * @implements CON-013 — activating any of those four cards calls
 * `onOpenReport` with that card's `MetricCardId`; `pages/index.tsx` resolves
 * it to exactly one report through `reportForMetricCard` (the one-to-one
 * routing table) and renders that report in place of this panel. The routing
 * lives in that one table, so no card here names a report itself.
 *
 * @implements COM-462 — the "draft without analysis N minutes" notice is
 * shown straight from the validation result (its warnings list, rendered
 * with the source's element id and the message carrying the wait in minutes);
 * the panel never recomputes the stale-draft condition and never touches the
 * source's status.
 *
 * @implements SCR-008 AC-3 — the Coverage and Orphans cards, and the
 * heatmap's per-aspect cells, are `role="button"` entry points into the
 * requirements tree via `onNavigateToUncovered`: Orphans opens the tree with
 * the "no relations" filter on; Coverage (or a heatmap cell) opens the tree
 * filtered to uncovered elements, scoped to that cell's aspect when one was
 * clicked. This is a pure view-state change (`pages/index.tsx`'s
 * section/aspect/tree-filter state) that never touches `useMetrics`'s shared
 * cache, so it can't trigger a second `run_metrics` call or surface a second
 * metrics tab. Cross-Aspect Links and Aspect Breakdown keep WID-032/CON-013's
 * detail-report routing (`onOpenReport`) since SCR-008 does not name them as
 * tree entry points.
 *
 * @implements CON-014 — "keyboard focus placed back on the metric card that
 * was activated". Every metric card renders with the stable DOM id its
 * `MetricCardId` maps to (`metricCardDomId`) and registers itself through a
 * callback ref; when the shell asks for a card via `focusCardId`, that ref
 * focuses the node the moment it is attached and reports back through
 * `onCardFocusRestored`. Driving it from the ref (instead of a DOM lookup in
 * the shell) is what guards against focusing before render: on a return that
 * remounts this panel while metrics are still loading, the card simply does
 * not exist yet, and the ref fires once it does. With `focusCardId` unset —
 * a normal first-time dashboard load — no card ever takes focus.
 */
"use client";

import { useCallback, useEffect, useRef, useState, useMemo, type ReactNode } from "react";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementTree } from "@/mcp/elementList";
import { uiText } from "@/config/uiPresentation";
import { useMetrics } from "@/mcp/useMetrics";
import { publishValidation, useLastValidation, useLastValidationAt } from "@/mcp/validationStore";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { CoverageHeatMap } from "@/components/CoverageHeatMap";
import { colors, font, spacing, radii } from "@/styles/theme";
import { resolveValidationIssueElementIds } from "@/components/validationIssueResolution";
import { metricCardDomId, type MetricCardId } from "@/reports/metricReportRouting";

export interface ValidationIssue {
  severity?: string;
  element_id?: string;
  message?: string;
  field?: string;
  [key: string]: unknown;
}

export interface ValidationResult {
  passed: boolean;
  errors: ValidationIssue[];
  warnings: ValidationIssue[];
  issues?: ValidationIssue[];
}

interface Props {
  className?: string;
  /** When set, an issue's element-id badge becomes clickable (e.g. to open
   * that element's detail) instead of plain text. */
  onNavigate?: (elementId: string) => void;
  /** SCR-008 AC-3: when set, the heatmap's aspect cells become clickable
   * entry points into the requirements tree, filtered to that aspect's
   * elements with no relations. Omit to keep the heatmap non-interactive.
   * The metric cards route to their detail reports instead — see
   * `onOpenReport`. */
  onNavigateToUncovered?: (aspect?: string) => void;
  /** WID-060: set false when the host (the dashboard) renders the heat map
   * itself from the shared `run_metrics` result. Defaults to true. */
  showHeatMap?: boolean;
  /** WID-032/CON-013: when set, every metric card that has a detail report
   * (Coverage, Orphans, Cross-Aspect Links, Aspect Breakdown) becomes an
   * activatable entry point into it, called with the activated card's id.
   * Omit to keep them as plain (non-interactive) data — same convention as
   * `onNavigateToUncovered` above. */
  onOpenReport?: (cardId: MetricCardId) => void;
  /** CON-014: which tab this panel opens on — `pages/index.tsx` passes
   * "metrics" once a report has been opened at least once, so returning
   * from a report restores the Metrics tab instead of resetting to
   * Issues. Defaults to "issues" (this panel's normal first-mount tab). */
  initialTab?: Tab;
  /** CON-014: the metric card that must take keyboard focus as soon as it is
   * rendered — the card a detail report was opened from, passed while the
   * dashboard is coming back into view. `null`/omitted (every ordinary
   * dashboard load) leaves focus alone. */
  focusCardId?: MetricCardId | null;
  /** CON-014: called once `focusCardId`'s card has actually been focused, so
   * the shell can drop the pending request instead of re-focusing the card on
   * later renders. */
  onCardFocusRestored?: () => void;
  /** The selected aspect: the Metrics tab is scoped to it and says so in its
   * heading; null/omitted shows the whole-model numbers. */
  aspect?: string | null;
  /** Host content rendered first inside this panel's SCR-008 root, so a
   * dashboard's own SCR-008 parts (WID-137, WID-060) sit inside the one
   * SCR-008 node instead of a second one around it.
   * @implements REQ-101 */
  lead?: ReactNode;
}
type Tab = "issues" | "metrics";

interface ValidationSession {
  requestId: string | null;
  result: ValidationResult | null;
  /** When `result` arrived (ms). */
  at?: number;
}

function readValidationSession(key: string): ValidationSession {
  try {
    const saved = sessionStorage.getItem(key);
    if (saved) return JSON.parse(saved) as ValidationSession;
  } catch { /* Storage can be disabled in embedded browsers. */ }
  return { requestId: null, result: null };
}

function saveValidationSession(key: string, session: ValidationSession): void {
  try { sessionStorage.setItem(key, JSON.stringify(session)); } catch { /* Keep the mounted state. */ }
}

// @implements DSC-022
// @implements STE-028
export function ValidationPanel({
  className,
  onNavigate,
  onNavigateToUncovered,
  showHeatMap = true,
  onOpenReport,
  initialTab = "issues",
  focusCardId = null,
  onCardFocusRestored,
  aspect: scopeAspect = null,
  lead,
}: Props) {
  const mcp = useMcp();
  const sessionKey = `spec-editor:validation:${mcp.requestScope}`;
  const [initialSession] = useState(() => readValidationSession(sessionKey));
  const requestIdRef = useRef<string | null>(initialSession.requestId);
  const requestController = useRef<AbortController | null>(null);
  const mounted = useRef(true);
  // null = validation has never been run (neutral state) — WID-058.
  const [ownValidation, setValidation] = useState<ValidationResult | null>(initialSession.result);
  // @implements REQ-391 — the status follows the shared last validation the dashboard figures come from.
  const sharedValidation = useLastValidation();
  const validation = ownValidation ?? sharedValidation;
  const validatedAt = useLastValidationAt();
  const [validating, setValidating] = useState(false);
  const [validationElapsedSeconds, setValidationElapsedSeconds] = useState(0);
  const [validationError, setValidationError] = useState<string | null>(
    initialSession.requestId ? "Validation may still be running. Retry reconnects to the same execution." : null,
  );

  useEffect(() => {
    mounted.current = true;
    if (initialSession.result) publishValidation(initialSession.result, initialSession.at ?? Date.now());
    return () => {
      mounted.current = false;
      requestController.current?.abort(new Error("Stopped waiting for validation"));
    };
  }, [initialSession]);

  // @implements STE-029
  const [activeTab, setActiveTab] = useState<Tab>(initialTab);

  // SCR-008: metrics come from the single shared hook — no local
  // `run_metrics` call or loading state here.
  /** @implements REQ-039 — the hook is enabled only while the Metrics tab is
   * the one in front, so a page load that opens on another tab (Issues, and
   * with it every diagram/pipeline page load that mounts this panel) issues
   * no `run_metrics` call; opening the tab starts the one call. */
  const { metrics, loading: metricsLoading, error: metricsError } =
    useMetrics(mcp, activeTab === "metrics");

  // WID-059: the current model's element ids, used to resolve each issue's
  // `element_id` before deciding whether its row is a working link. Loaded
  // once on mount, same as metrics — validation results reference elements
  // that already exist by the time the panel mounts.
  const [knownElementIds, setKnownElementIds] = useState<Set<string>>(
    () => new Set(),
  );
  useEffect(() => {
    let cancelled = false;
    // REQ-038: shared with the tree/diagram's own read of the same list.
    fetchElementTree<{ elements: { id: string }[] }>(mcp)
      .then((list) => {
        if (cancelled) return;
        setKnownElementIds(new Set((list.elements || []).map((e) => e.id)));
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [mcp]);

  // Tracks the in-flight request synchronously (state updates alone can lag
  // a rapid double-click by a render) so a second click while one call is
  // still outstanding is a no-op — WID-058's "no parallel run" guard.
  const validatingRef = useRef(false);

  // Bound each wait. Stopping the wait never cancels backend mutations;
  // retries keep the durable identity until the report has been received.
  // @implements CON-020 — the validate wait ends at 10 s with retry.
  // @implements SRC-BUG-547
  useEffect(() => {
    if (!validating) return;
    const startedAt = Date.now();
    const timer = window.setInterval(() => {
      setValidationElapsedSeconds(Math.floor((Date.now() - startedAt) / 1000));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [validating]);

  /** @implements WID-058 — the sole call to the validate tool, run only
   * from this "Validate" button's onClick handler; guarded against
   * concurrent invocation while a request is already in flight. */
  const startValidation = useCallback((acknowledgeFailed: boolean) => {
    if (validatingRef.current) return;
    validatingRef.current = true;
    setValidationElapsedSeconds(0);
    setValidating(true);
    setValidationError(null);
    // A release starts a new run under a fresh identity.
    if (acknowledgeFailed) requestIdRef.current = null;
    const requestId = requestIdRef.current ?? Array.from(
      crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0"),
    ).join("");
    requestIdRef.current = requestId;
    saveValidationSession(sessionKey, { requestId, result: validation });
    const controller = new AbortController();
    requestController.current = controller;
    mcp
      .callToolJson<ValidationResult>("run_validate", acknowledgeFailed ? { request_id: requestId, acknowledge_failed: true } : { request_id: requestId }, { signal: controller.signal, timeoutMs: 10_000 }) // onClick: handleValidateClick
      .then((v) => {
        if (!mounted.current || controller.signal.aborted) return;
        requestIdRef.current = null;
        const at = Date.now();
        saveValidationSession(sessionKey, { requestId: null, result: v, at });
        setValidation(v);
        publishValidation(v, at);
        setValidationError(null);
      })
      .catch((err: unknown) => {
        if (!mounted.current) return;
        const message = err instanceof Error ? err.message : "Validation response was not received";
        // Only this explicit backend outcome proves no fixes/refines began.
        // Every uncertain error retains the identity for safe reconnection.
        const notStarted = message.startsWith("Validation did not start. Safe to try again:");
        if (notStarted) {
          requestIdRef.current = null;
          saveValidationSession(sessionKey, { requestId: null, result: validation });
        }
        setValidationError(
          notStarted ? message : `${message}. Previous results are preserved. Retry reconnects to the same validation; it does not start a second execution.`,
        );
      })
      .finally(() => {
        validatingRef.current = false;
        requestController.current = null;
        if (!mounted.current) return;
        setValidating(false);
      });
  }, [mcp, sessionKey, validation]);
  const handleValidateClick = useCallback(() => startValidation(false), [startValidation]);
  /** @implements WID-058 — release action: ends the hold of a failed run and starts one new run. */
  const handleReleaseClick = useCallback(() => startValidation(true), [startValidation]);
  // The pinned error of a failed/interrupted run (the server holds the slot).
  const failedRun = validationError !== null && /^Validation \S+ (failed|interrupted):/.test(validationError);

  // Normalize server shapes → component expectations
  const allIssues = useMemo(() => {
    if (!validation) return [];
    const errors = validation.errors || [];
    const warnings = validation.warnings || [];
    return [
      ...errors.map((e: ValidationIssue) => ({ ...e, severity: "error" })),
      ...warnings.map((w: ValidationIssue) => ({ ...w, severity: "warning" })),
    ];
  }, [validation]);

  // WID-059: resolve each issue's element id against the current model
  // before render — a row only becomes a link when its id resolves.
  const resolvedIssues = useMemo(
    () => resolveValidationIssueElementIds(allIssues, knownElementIds),
    [allIssues, knownElementIds],
  );

  // CON-014: the Aspect Breakdown widget is not a `MetricCard`, so it takes
  // the same focus-restore ref directly (the hook must run before this
  // component's metrics-loading early returns, like every other hook here).
  const breakdownFocusRef = useMetricCardFocus(
    "aspect-breakdown",
    focusCardId,
    onCardFocusRestored,
  );

  const scopedRow = scopeAspect
    ? metrics?.coverage_by_aspect?.find((r) => r.aspect_id === scopeAspect || r.aspect_name === scopeAspect)
    : undefined;
  const coveragePct = metrics
    ? Math.round(((scopeAspect ? scopedRow?.coverage_ratio : metrics.coverage_ratio) || 0) * 100)
    : 0;
  // CON-032: the Verified cards read the selected aspect's row, or the
  // whole-model row (`all_aspects`) when no aspect is selected.
  const figures = scopeAspect ? scopedRow : metrics?.all_aspects;
  const pctOf = (r: number | null | undefined) => (r == null ? "—" : `${Math.round(r * 100)}%`);
  const verifiedDesign = pctOf(figures?.verified_design_ratio);
  const verifiedRun = figures?.verified_run_na ? uiText("dashVerifiedRunNa") : pctOf(figures?.verified_run_ratio);
  const orphans = metrics?.orphan_elements ?? 0;
  const crossLinks = metrics?.cross_aspect_relationships ?? 0;
  const avgInner = (scopeAspect ? scopedRow?.avg_inner_links : metrics?.avg_inner_links) ?? 0;
  const avgOuter = (scopeAspect ? scopedRow?.avg_outer_links : metrics?.avg_outer_links) ?? 0;
  const allAspects = metrics?.aspects ?? {};
  const aspects = scopeAspect
    ? Object.fromEntries(Object.entries(allAspects).filter(([name]) => name === scopeAspect))
    : allAspects;
  const totalElements = scopeAspect ? (scopedRow?.total_elements ?? 0) : (metrics?.total_elements ?? 0);

  // WID-032: a metric box is only a live drill-down when the detail-report
  // feature is wired in *and* the metric behind it has data; otherwise the
  // box renders as a disabled button (see `MetricCard`).
  const reportsEnabled = !!onOpenReport;
  const breakdownReportAvailable =
    reportsEnabled && Object.keys(aspects).length > 0;

  const hasRun = validation !== null;
  const passed = validation?.passed ?? false;
  const summaryBackground = !hasRun
    ? colors.bg.input
    : passed
      ? colors.interactive.selected
      : "rgba(244, 67, 54, 0.1)";
  const summaryBorder = !hasRun
    ? colors.border.default
    : passed
      ? colors.accent.success
      : colors.accent.error;

  return (
    <div className={className} style={S.container} data-spec-id="SCR-008">
      {lead}
      <div
        data-spec-id="WID-007"
        style={{
          ...S.summary,
          background: summaryBackground,
          borderColor: summaryBorder,
        }}
      >
        <span style={S.summaryIcon}>
          {validating ? "⏳" : !hasRun ? "◌" : passed ? "✅" : "❌"}
        </span>
        <span style={S.summaryText} role="status" aria-live="polite">
          {validating
            ? validationElapsedSeconds >= 10
              ? `Validation is still running (${validationElapsedSeconds}s)`
              : `Validating… ${validationElapsedSeconds}s (wait limit 10s)`
            : !hasRun
              ? "Validation has not been run yet"
              : `${passed
                ? "All checks passed"
                : `${allIssues.length} issue${allIssues.length !== 1 ? "s" : ""} found`}${validatedAt ? ` · validated ${new Date(validatedAt).toLocaleTimeString()}` : ""}`}
        </span>
        {validationError && (
          <span style={{ ...S.issueField, flexBasis: "100%", order: 1, overflowWrap: "anywhere" }} role="alert">⚠️ {validationError}</span>
        )}
        <button
          type="button"
          data-spec-id="WID-058"
          style={S.rerunBtn}
          disabled={validating}
          aria-busy={validating}
          onClick={handleValidateClick}
          data-tip="Run the spec's validation checks now."
        >
          {validating ? "Validating…" : requestIdRef.current ? "Retry validation" : hasRun ? "↻ Validate" : "Validate"}
        </button>
        {failedRun && !validating && (
          <button
            type="button"
            data-testid="validation-release"
            style={S.rerunBtn}
            onClick={handleReleaseClick}
            data-tip="Release the failed run and start one new validation."
          >
            Release and re-run
          </button>
        )}
        {validating && (
          <button type="button" style={S.rerunBtn} onClick={() => requestController.current?.abort(
            new Error("Stopped waiting. Validation may continue on the server"),
          )}>
            Stop waiting
          </button>
        )}
      </div>

      <div style={S.tabs} data-spec-id="WID-008">
        {(["issues", "metrics"] as Tab[]).map((t) => (
          <button
            key={t}
            style={{ ...S.tab, ...(activeTab === t ? S.tabActive : {}) }}
            onClick={() => setActiveTab(t)}
            data-tip={
              t === "issues"
                ? "Show the list of validation errors and warnings."
                : "Show project-wide metrics: elements, coverage, orphans, cross-aspect links."
            }
          >
            {t === "issues" ? `Issues (${allIssues.length})` : "Metrics"}
          </button>
        ))}
      </div>

      {activeTab === "issues" && (
        <div style={S.list}>
          {!hasRun && (
            <div style={S.empty}>
              Click "Validate" above to check the specification.
            </div>
          )}
          {hasRun && allIssues.length === 0 && (
            <div style={S.empty}>
              ✨ No issues — specification is consistent
            </div>
          )}
          {resolvedIssues.map(({ issue, elementId, resolvable }, i) => (
            <div
              key={i}
              style={{
                ...S.issueItem,
                borderLeftColor:
                  issue.severity === "error"
                    ? colors.accent.error
                    : colors.accent.warning,
              }}
            >
              <div style={S.issueHeader}>
                <span
                  style={{
                    ...S.severity,
                    color:
                      issue.severity === "error"
                        ? colors.accent.error
                        : colors.accent.warning,
                  }}
                >
                  {issue.severity === "error" ? "🔴" : "🟡"}{" "}
                  {(issue.severity || "info").toUpperCase()}
                </span>
                {/* WID-059: only a resolvable id becomes a link — an id the
                    current model doesn't have stays plain text (no dead
                    controls). */}
                {resolvable && elementId && onNavigate ? (
                  <button
                    type="button"
                    style={S.issueEidLink}
                    onClick={() => onNavigate(elementId)}
                    data-spec-id="WID-059"
                    data-tip="Open this element's detail."
                  >
                    {elementId}
                  </button>
                ) : (
                  elementId && <span style={S.issueEid}>{elementId}</span>
                )}
              </div>
              {issue.message && <p style={S.issueMsg}>{issue.message}</p>}
              {issue.field && (
                <span style={S.issueField}>Field: {issue.field}</span>
              )}
            </div>
          ))}
        </div>
      )}

      {/* REQ-039: the metrics tab is where the one `run_metrics` call is
          started, so it — not the whole panel — owns the loading/error
          state of that call. The Issues tab renders regardless. */}
      {activeTab === "metrics" && metricsLoading && (
        <LoadingState message="Loading metrics..." />
      )}
      {activeTab === "metrics" && metricsError && (
        <ErrorBanner message={metricsError} />
      )}

      {activeTab === "metrics" && metrics && (
        <div style={S.grid}>
          <h3 style={{ width: "100%", margin: 0 }} data-testid="metrics-heading">
            {scopeAspect ? uiText("metricsHeadingAspect", { aspect: scopeAspect }) : uiText("metricsHeadingModel")}
          </h3>
          <MetricCard value={totalElements} label="Total Elements" />
          <MetricCard value={Object.keys(aspects).length} label="Aspects" />
          <MetricCard
            value={`${coveragePct}%`}
            label="Coverage"
            info
            infoTip={uiText("metricsCoverageTip")}
            color={
              coveragePct >= 80 ? colors.accent.success : colors.accent.warning
            }
            reportAvailable={reportsEnabled && metrics.coverage_ratio != null}
            onClick={onOpenReport ? () => onOpenReport("coverage") : undefined}
            cardId="coverage"
            focusCardId={focusCardId}
            onCardFocusRestored={onCardFocusRestored}
            dataTestId="metric-card-coverage"
            dataTip="Open the Traceability Matrix Report."
            ariaLabel={`Coverage ${coveragePct}%. Opens the Traceability Matrix Report.`}
          />
          <MetricCard
            value={verifiedDesign}
            label={uiText("metricsVerifiedDesignLabel")}
            info
            infoTip={uiText("dashVerifiedDesignTip")}
            dataTestId="metric-card-verified-design"
          />
          <MetricCard
            value={verifiedRun}
            label={uiText("metricsVerifiedRunLabel")}
            info
            infoTip={uiText("dashVerifiedRunTip")}
            dataTestId="metric-card-verified-run"
          />
          {/* @implements CON-058 — average links per element, one decimal. */}
          <MetricCard
            value={avgInner.toFixed(1)}
            label="Inner links / element"
            dataTestId="metric-card-inner-links"
            dataTip="Average number of relationships per element whose target is in the same aspect (parent/children and deprecated elements excluded)."
          />
          <MetricCard
            value={avgOuter.toFixed(1)}
            label="Outer links / element"
            dataTestId="metric-card-outer-links"
            dataTip="Average number of relationships per element whose target is in another aspect (parent/children and deprecated elements excluded)."
          />
          {!scopeAspect && (<>
          <MetricCard
            value={orphans}
            label="Orphans"
            color={orphans === 0 ? colors.accent.success : colors.accent.error}
            reportAvailable={reportsEnabled && metrics.orphan_elements != null}
            onClick={onOpenReport ? () => onOpenReport("orphan-elements") : undefined}
            cardId="orphan-elements"
            focusCardId={focusCardId}
            onCardFocusRestored={onCardFocusRestored}
            dataTestId="metric-card-orphans"
            dataTip="Open the Orphan Elements Report."
            ariaLabel={`Orphans ${orphans}. Opens the Orphan Elements Report.`}
          />
          <MetricCard
            value={crossLinks}
            label="Cross-aspect Links"
            reportAvailable={
              reportsEnabled && metrics.cross_aspect_relationships != null
            }
            onClick={onOpenReport ? () => onOpenReport("cross-aspect-relationships") : undefined}
            cardId="cross-aspect-relationships"
            focusCardId={focusCardId}
            onCardFocusRestored={onCardFocusRestored}
            dataTestId="metric-card-cross-aspect"
            dataTip="Open the Cross-Aspect Relationship Matrix report."
            ariaLabel={`Cross-aspect Links ${crossLinks}. Opens the Cross-Aspect Relationship Matrix report.`}
          />
          </>)}

          {Object.keys(aspects).length > 0 && (
            <div
              ref={breakdownFocusRef}
              style={{
                ...S.breakdown,
                ...(breakdownReportAvailable ? S.breakdownClickable : {}),
              }}
              className={
                breakdownReportAvailable ? "validation-metric-card-clickable" : undefined
              }
              id={metricCardDomId("aspect-breakdown")}
              data-spec-id="WID-009"
              data-testid="metric-card-aspect-breakdown"
              role="button"
              tabIndex={breakdownReportAvailable ? 0 : -1}
              aria-label={`Elements per Aspect, ${Object.keys(aspects).length} aspect${Object.keys(aspects).length === 1 ? "" : "s"}. Opens the Aspect Breakdown report.`}
              aria-disabled={breakdownReportAvailable ? undefined : true}
              onClick={
                breakdownReportAvailable ? () => onOpenReport!("aspect-breakdown") : undefined
              }
              onKeyDown={
                breakdownReportAvailable
                  ? (e) => {
                      if (e.key !== "Enter" && e.key !== " ") return;
                      e.preventDefault();
                      onOpenReport!("aspect-breakdown");
                    }
                  : undefined
              }
            >
              <h4 style={S.breakdownTitle}>Elements per Aspect</h4>
              {Object.entries(aspects).map(([aspect, count]) => (
                <div key={aspect} style={S.breakdownRow}>
                  <span style={S.breakdownLabel}>{aspect}</span>
                  <div style={S.bar}>
                    <div
                      style={{
                        ...S.barFill,
                        width: `${Math.min(100, (count / totalElements) * 100)}%`,
                      }}
                    />
                  </div>
                  <span style={S.breakdownCount}>{count}</span>
                </div>
              ))}
            </div>
          )}

          {/* SCR-008: reads the same `metrics` this tab already loaded via
              `useMetrics` — no data request of its own (WID-060). */}
          {showHeatMap && metrics?.coverage_by_aspect && (
            <CoverageHeatMap
              aspects={metrics.coverage_by_aspect.filter(
                (r) => !scopeAspect || r.aspect_id === scopeAspect || r.aspect_name === scopeAspect,
              )}
              onAspectClick={
                onNavigateToUncovered
                  ? (aspectId) => onNavigateToUncovered(aspectId)
                  : undefined
              }
            />
          )}
        </div>
      )}
    </div>
  );
}

/**
 * CON-014: gives a metric card the ref that restores keyboard focus to it.
 *
 * A callback ref, not an effect over a stored ref: React runs it with the
 * card's node at the exact moment that node is attached, which is the guard
 * against focusing before render — while the card is absent (metrics still
 * loading, or the Issues tab in front) nothing is focused and, just as
 * importantly, `onCardFocusRestored` is not called, so the shell keeps the
 * pending request until the card really appears. A `focusCardId` that
 * changes while the card is already mounted re-creates the callback, which
 * React re-invokes with the same node. `focusCardId === null` (an ordinary
 * dashboard load) never focuses anything.
 */
function useMetricCardFocus(
  cardId: MetricCardId | undefined,
  focusCardId: MetricCardId | null,
  onCardFocusRestored?: () => void,
) {
  const wanted = cardId !== undefined && cardId === focusCardId;
  return useCallback(
    (node: HTMLDivElement | null) => {
      if (!node || !wanted) return;
      node.focus();
      onCardFocusRestored?.();
    },
    [wanted, onCardFocusRestored],
  );
}

/**
 * One metric box on the Metrics Dashboard.
 *
 * @implements WID-032 — the card's whole interaction/accessibility contract
 * lives here, so every card gets the identical one: `role="button"` and an
 * `aria-label` naming the metric and its current value (the value text
 * itself is rendered unchanged either way). Whether that button is live is
 * `reportAvailable`'s single decision: available → pointer cursor +
 * hover/focus-visible styling (`.validation-metric-card-clickable`),
 * `tabIndex=0` and one activation handler shared by click, Enter and Space;
 * unavailable (no data, or the report feature not wired in — Total
 * Elements and Aspects have no detail report at all) → `aria-disabled="true"`,
 * `tabIndex=-1` so it is not a tab stop, no pointer cursor and no activation
 * handler at all, so activation is a no-op.
 *
 * WID-032 is marked here with `@implements` rather than with a
 * `data-spec-id` on the card: the model makes CON-013/CON-014 parts of
 * WID-032, but their DOM (the detail report and its Back control) replaces
 * this whole panel instead of rendering inside a card, so a marker here
 * would assert a containment REQ-006's nesting rule can never see.
 */
function MetricCard({
  value,
  label,
  color,
  reportAvailable = false,
  onClick,
  cardId,
  focusCardId = null,
  onCardFocusRestored,
  dataTestId,
  dataTip,
  ariaLabel,
  info = false,
  infoTip,
}: {
  value: string | number;
  label: string;
  color?: string;
  /** WID-032: is there a detail report to drill into right now — the data
   * behind it is present and the report feature is wired in? `false` (the
   * default: Total Elements and Aspects have no report at all) renders the
   * card as a disabled button instead of a live one. */
  reportAvailable?: boolean;
  /** WID-032/CON-013: opens this metric's detail report. Runs only while
   * `reportAvailable`; an unavailable card never wires it up. */
  onClick?: () => void;
  /** CON-014: which metric card this is — the card's stable DOM id comes
   * from it (`metricCardDomId`) and it is what `focusCardId` is matched
   * against on return from a detail report. Omit for a card that is not part
   * of the dashboard's addressable set (Total Elements, Aspects). */
  cardId?: MetricCardId;
  focusCardId?: MetricCardId | null;
  onCardFocusRestored?: () => void;
  dataTestId?: string;
  dataTip?: string;
  /** SCR-008 AC-3: accessible name for the button — announced by screen
   * readers instead of the raw value/label text nodes. WID-032 requires it
   * to carry the metric's title and its current value, which is also what
   * the default (`"<label> <value>"`) gives a card that names no report. */
  ariaLabel?: string;
  /** CON-032: a ⓘ next to a ratio figure, explaining it through the shared
   * Tooltip layer (hover, focus and tap; it sets `aria-describedby`). */
  info?: boolean;
  infoTip?: string;
}) {
  const interactive = reportAvailable && !!onClick;
  const focusRef = useMetricCardFocus(cardId, focusCardId, onCardFocusRestored);
  return (
    <div
      ref={focusRef}
      className={interactive ? "validation-metric-card-clickable" : undefined}
      style={{ ...S.card, ...(interactive ? S.cardInteractive : {}) }}
      id={cardId ? metricCardDomId(cardId) : undefined}
      role="button"
      tabIndex={interactive ? 0 : -1}
      aria-label={ariaLabel ?? `${label} ${value}`}
      aria-disabled={interactive ? undefined : true}
      onClick={interactive ? onClick : undefined}
      onKeyDown={
        interactive
          ? (e) => {
              if (e.key !== "Enter" && e.key !== " ") return;
              e.preventDefault();
              onClick!();
            }
          : undefined
      }
      data-testid={dataTestId}
      data-tip={dataTip}
    >
      <span style={{ ...S.cardValue, color: color || colors.text.primary }}>
        {value}
        {info && (
          <span tabIndex={0} data-tip={infoTip} aria-label={infoTip} data-testid="metric-card-info">
            {" ⓘ"}
          </span>
        )}
      </span>
      <span style={S.cardLabel}>{label}</span>
    </div>
  );
}

const S = {
  container: {
    background: colors.bg.panel,
    borderRadius: radii.xl,
    border: `1px solid ${colors.border.default}`,
    overflow: "hidden",
  },
  summary: {
    display: "flex",
    flexWrap: "wrap",
    alignItems: "center",
    gap: spacing.md,
    padding: `${spacing.lg}px ${spacing.xl}px`,
    borderBottom: "1px solid",
  },
  summaryIcon: { fontSize: font.size.xxl },
  summaryText: {
    flex: "1 1 180px",
    minWidth: 0,
    fontSize: font.size.xl,
    fontWeight: 600,
    color: colors.text.primary,
  },
  rerunBtn: {
    flexShrink: 0,
    marginLeft: "auto",
    padding: `${spacing.xs}px ${spacing.md}px`,
    background: colors.bg.input,
    border: `1px solid ${colors.border.default}`,
    borderRadius: radii.sm,
    color: colors.text.muted,
    fontSize: font.size.sm,
    fontFamily: "inherit",
    cursor: "pointer",
    whiteSpace: "nowrap" as const,
  },
  tabs: { display: "flex", borderBottom: `1px solid ${colors.border.default}` },
  tab: {
    flex: 1,
    padding: `${spacing.md}px ${spacing.xl}px`,
    background: "none",
    border: "none",
    color: colors.text.muted,
    fontSize: font.size.md,
    fontWeight: 600,
    cursor: "pointer",
    textTransform: "uppercase" as const,
    fontFamily: "inherit",
    borderBottomWidth: 2,
    borderBottomStyle: "solid" as const,
    borderBottomColor: "transparent",
    transition: "all 0.15s",
  },
  tabActive: {
    color: colors.accent.primary,
    borderBottomColor: colors.accent.primary,
  },
  list: { padding: spacing.md, maxHeight: 400, overflowY: "auto" as const },
  issueItem: {
    padding: "10px 12px",
    marginBottom: spacing.sm,
    background: "rgba(255,255,255,0.03)",
    borderRadius: radii.md,
    borderLeft: "3px solid",
  },
  issueHeader: {
    display: "flex",
    alignItems: "center",
    gap: spacing.md,
    marginBottom: 4,
  },
  severity: { fontSize: font.size.sm, fontWeight: 700 },
  issueEid: {
    fontFamily: font.mono,
    fontSize: font.size.md,
    color: colors.accent.primary,
  },
  issueEidLink: {
    fontFamily: font.mono,
    fontSize: font.size.md,
    color: colors.accent.primary,
    background: "none",
    border: "none",
    padding: 0,
    cursor: "pointer",
    textDecoration: "underline",
  },
  issueMsg: {
    margin: 0,
    fontSize: font.size.lg,
    color: colors.text.secondary,
    lineHeight: 1.4,
  },
  issueField: {
    fontSize: font.size.sm,
    color: colors.text.dim,
    marginTop: 4,
    display: "inline-block",
  },
  empty: {
    padding: 40,
    textAlign: "center" as const,
    color: colors.accent.success,
  },
  grid: {
    padding: spacing.xl,
    display: "flex",
    flexWrap: "wrap" as const,
    gap: 10,
  },
  card: {
    flex: "1 1 calc(33% - 10px)",
    minWidth: 100,
    background: "rgba(255,255,255,0.03)",
    borderRadius: radii.lg,
    padding: spacing.lg,
    textAlign: "center" as const,
    display: "flex",
    flexDirection: "column" as const,
    gap: 4,
  },
  cardInteractive: { cursor: "pointer" },
  cardValue: { fontSize: 24, fontWeight: 700, color: colors.text.primary },
  cardLabel: {
    fontSize: font.size.sm,
    color: colors.text.muted,
    textTransform: "uppercase" as const,
  },
  breakdown: {
    width: "100%",
    marginTop: spacing.md,
    padding: spacing.lg,
    background: "rgba(255,255,255,0.02)",
    borderRadius: radii.lg,
  },
  breakdownClickable: { cursor: "pointer" },
  breakdownTitle: {
    margin: "0 0 10px 0",
    fontSize: font.size.md,
    color: colors.text.muted,
    textTransform: "uppercase" as const,
  },
  breakdownRow: {
    display: "flex",
    alignItems: "center",
    gap: spacing.md,
    marginBottom: spacing.sm,
  },
  breakdownLabel: {
    fontSize: font.size.sm,
    color: colors.text.tertiary,
    minWidth: 100,
  },
  bar: {
    flex: 1,
    height: 6,
    background: colors.bg.input,
    borderRadius: radii.sm,
    overflow: "hidden",
  },
  barFill: {
    height: "100%",
    background: colors.accent.primary,
    borderRadius: radii.sm,
    transition: "width 0.3s",
  },
  breakdownCount: {
    fontSize: font.size.sm,
    color: colors.text.dim,
    minWidth: 30,
    textAlign: "right" as const,
  },
} satisfies Record<string, React.CSSProperties>;
