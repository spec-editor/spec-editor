"use client";

/**
 * AspectDashboard — design × text with no element selected: one aspect's
 * dashboard, or one row per aspect for the whole model. No diagram.
 *
 * @implements CON-032 — Requirements, By status, Reviewed, Verified (design),
 * Verified (run) from the one shared `run_metrics` call via `useMetrics` (no
 * per-element `element_view`, no `element_attributes`, no `journal_query`),
 * and validation counts by severity taken from the panel's last run
 * (`validationStore`), never from a validation run started here.
 * @implements CON-060 — a ratio cell is a skeleton until `run_metrics`
 * answers, never 0 %, and carries the no-data tooltip when it has no value.
 * @implements CON-033 — with nothing selected, the same dashboard with one
 * row per aspect.
 * @implements CON-033.render_spec_summary_table — Spec summary table headers and aspect column stay on one line.
 * @implements CON-034 — a validation count opens the list of the issues
 * behind it; an issue row selects its element in the tree and shows it.
 * @implements WID-079
 * @implements COM-014 — dashboard cells use the shared report table styles.
 * @implements COM-1159 — the metrics aspect dashboard lists its KPIs from `kpi_values`.
 * @implements COM-007 — the dashboard itself renders validation and metrics
 * (`ValidationPanel`: run_validation on its button, render_issues,
 * render_metrics from the shared `run_metrics` result); the page no longer
 * mounts them on its own.
 * @implements WID-032 — the metric cards are on screen as soon as the
 * dashboard is (the page opens `ValidationPanel` on them), each one a
 * button into its CON-013 report.
 * @implements REQ-072 — header and heat-map tooltips are catalog entries.
 * @implements CON-052 — every header and value cell explains their figure through the shared `data-tip` Tooltip layer.
 * @implements WID-060 — the coverage heat map, fed from the same shared
 * `run_metrics` result as the cards.
 */
import { activeCountLabel } from "@/graph/countLabel";
import { ElementTicker } from "../../components/ElementTicker";
import { useEffect, useMemo, useState, type ComponentProps } from "react";
import { readStandEnvFromUrl } from "@/views/workspace/standUrl";
import { CoverageHeatMap } from "@/components/CoverageHeatMap";
import { KpiList } from "@/views/kpi/KpiViews";
import { AutoValidationPanel } from "./AutoValidationPanel";
import { ValidationPanel } from "@/components/ValidationPanel";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementTree } from "@/mcp/elementList";
import { uiText } from "@/config/uiPresentation";
import { useMetrics, type AspectCoverage } from "@/mcp/useMetrics";
import { useLastValidation } from "@/mcp/validationStore";

interface El {
  id: string;
  aspect: string;
  status?: string;
}

type Severity = "error" | "warning";

type ValidationContentProps = Omit<ComponentProps<typeof ValidationPanel>, "className" | "onNavigate" | "aspect">;

// @implements CON-033.render_spec_summary_table
export function AspectDashboard({
  aspect,
  onSelectElement,
  ...validationContent
}: {
  aspect: string | null;
  onSelectElement: (id: string) => void;
} & ValidationContentProps) {
  const mcp = useMcp();
  const [elements, setElements] = useState<El[] | null>(null);
  const [drill, setDrill] = useState<{ aspect: string; severity: Severity } | null>(null);
  const [unverified, setUnverified] = useState<{ aspect: string; ids: string[] } | null>(null);
  const host = useMemo(() => (typeof window === "undefined" ? null : readStandEnvFromUrl()), []);
  // REQ-048: run_metrics starts once the element list is in, not in the
  // page's first burst of calls, so it is not queued behind them.
  // @implements STE-017 — enabled only while this dashboard is mounted.
  const { metrics } = useMetrics(mcp, elements !== null, host);
  const validation = useLastValidation();

  useEffect(() => {
    let cancelled = false;
    fetchElementTree<{ elements: El[] }>(mcp)
      .then((l) => !cancelled && setElements(l.elements || []))
      .catch(() => !cancelled && setElements([]));
    return () => {
      cancelled = true;
    };
  }, [mcp]);

  const byAspect = useMemo(() => {
    const m = new Map<string, El[]>();
    for (const e of elements || []) {
      if (!m.has(e.aspect)) m.set(e.aspect, []);
      m.get(e.aspect)!.push(e);
    }
    return m;
  }, [elements]);

  const aspectOf = useMemo(() => {
    const m = new Map<string, string>();
    for (const e of elements || []) m.set(e.id, e.aspect);
    return m;
  }, [elements]);

  const rows = useMemo(() => {
    const m = new Map<string, AspectCoverage>();
    for (const r of metrics?.coverage_by_aspect ?? []) m.set(r.aspect_id, r);
    return m;
  }, [metrics]);

  const issues = useMemo(() => {
    const out: { severity: Severity; element_id?: string; message?: string }[] = [];
    for (const e of validation?.errors || []) out.push({ ...e, severity: "error" });
    for (const w of validation?.warnings || []) out.push({ ...w, severity: "warning" });
    return out;
  }, [validation]);

  const issueCount = (a: string, s: Severity) =>
    issues.filter((i) => i.severity === s && i.element_id && aspectOf.get(i.element_id) === a).length;

  if (!elements) return <div className="empty-state" data-testid="aspect-dashboard-loading">{uiText("loading")}</div>;

  const aspects = aspect ? [aspect] : [...byAspect.keys()].sort();
  const validated = validation !== null;

  // A ratio cell: skeleton until run_metrics answers, never 0 %; a dash with
  // the no-data tooltip when the aspect has no value.
  // @implements CON-060 — `noDataTip` overrides the dash's tooltip (no verify records).
  const ratioCell = (testId: string, tip: string, ratio: number | null | undefined, noDataTip?: string) => {
    const noData = metrics !== null && (ratio === null || ratio === undefined);
    return (
      <td
        data-testid={testId}
        tabIndex={0}
        data-tip={noData ? noDataTip ?? uiText("dashNoDataTip") : tip}
      >
        {metrics === null ? (
          <span
            data-testid={`${testId}-skeleton`}
            aria-busy="true"
            style={{ display: "inline-block", width: 36, height: "1em", background: "currentColor", opacity: 0.15, borderRadius: 3 }}
          />
        ) : noData ? (
          "—"
        ) : (
          `${Math.round((ratio as number) * 100)}%`
        )}
      </td>
    );
  };

  const runCell = (a: string, row: AspectCoverage | undefined) => {
    const tip = uiText("dashVerifiedRunTip");
    if (metrics === null) return ratioCell("aspect-verified-run", tip, undefined);
    if (!row || row.verified_run_na || row.verified_run_ratio == null) {
      return (
        <td data-testid="aspect-verified-run" tabIndex={0} data-tip={uiText("dashNoDataTip")}>
          {uiText("dashVerifiedRunNa")}
        </td>
      );
    }
    const share = Math.round(row.verified_run_ratio * 100);
    const stale = row.verified_run_unverified_since;
    return (
      <td data-testid="aspect-verified-run" tabIndex={0} data-tip={tip}>
        {stale ? (
          <button
            data-testid="verified-run-unverified"
            onClick={() => setUnverified({ aspect: a, ids: stale.element_ids })}
          >
            {uiText("dashVerifiedRunValue", { share, count: stale.element_ids.length, revision: stale.revision })}
          </button>
        ) : (
          `${share}%`
        )}
      </td>
    );
  };

  const countButton = (a: string, s: Severity) =>
    validated ? (
      <button
        data-testid={`validation-count-${s}`}
        onClick={() => setDrill({ aspect: a, severity: s })}
        disabled={issueCount(a, s) === 0}
      >
        {issueCount(a, s)}
      </button>
    ) : (
      <span data-testid={`validation-count-${s}`}>—</span>
    );

  const drillIssues = drill
    ? issues.filter(
        (i) => i.severity === drill.severity && i.element_id && aspectOf.get(i.element_id) === drill.aspect,
      )
    : [];

  return (
    <div data-spec-id="WID-079" style={{ display: "contents" }}>
    <div
      data-spec-id={aspect ? "CON-032" : "CON-033"}
      data-testid={aspect ? "aspect-dashboard" : "model-dashboard"}
      className="themed-panel"
      style={{ overflow: "auto" }}
    >
      {/* @implements CON-033.render_spec_summary_table */}
      <table className="report-table">
        <thead>
          <tr>
            <th>{uiText("dashColAspect")}</th>
            <th tabIndex={0} data-tip={uiText("dashRequirementsTip")}>{uiText("dashColRequirements")}</th>
            <th tabIndex={0} data-tip={uiText("dashByStatusTip")}>{uiText("dashColByStatus")}</th>
            <th tabIndex={0} data-tip={uiText("dashReviewedTip")}>{uiText("dashColReviewed")}<span aria-hidden="true"> ⓘ</span></th>
            <th tabIndex={0} data-tip={uiText("dashVerifiedDesignTip")}>{uiText("dashColVerifiedDesign")}<span aria-hidden="true"> ⓘ</span></th>
            <th tabIndex={0} data-tip={uiText("dashVerifiedRunTip")}>
              {uiText("dashColVerifiedRun")}<span aria-hidden="true"> ⓘ</span>
              {metrics?.host ? ` (${metrics.host})` : ""}
            </th>
            <th tabIndex={0} data-tip={uiText("dashErrorsTip")}>{uiText("dashColErrors")}</th>
            <th tabIndex={0} data-tip={uiText("dashWarningsTip")}>{uiText("dashColWarnings")}</th>
          </tr>
        </thead>
        <tbody>
          {aspects.map((a) => {
            const els = byAspect.get(a) || [];
            const row = rows.get(a);
            const status = new Map<string, number>();
            for (const e of els) status.set(e.status || "none", (status.get(e.status || "none") || 0) + 1);
            return (
              <tr key={a} data-testid="aspect-dashboard-row">
                <td>{a}</td>
                <td data-testid="aspect-total" aria-label={activeCountLabel(els, "elements")} data-count-label={activeCountLabel(els, "elements")} tabIndex={0} data-tip={uiText("dashRequirementsTip")}>{els.length}</td>
                <td data-testid="aspect-statuses" tabIndex={0} data-tip={uiText("dashByStatusTip")}>
                  {[...status].map(([s, n]) => `${s}: ${n}`).join(", ") || "—"}
                </td>
                {ratioCell("aspect-reviewed", uiText("dashReviewedTip"), row?.reviewed_ratio)}
                {/* CON-060: — rather than 0 % when no element has a verify record. */}
                {row?.no_verify_records
                  ? ratioCell("aspect-verified-design", uiText("dashVerifiedDesignTip"), null, uiText("dashNoVerifyRecordsTip"))
                  : ratioCell("aspect-verified-design", uiText("dashVerifiedDesignTip"), row?.verified_design_ratio)}
                {runCell(a, row)}
                <td data-tip={uiText("dashErrorsTip")}>{countButton(a, "error")}</td>
                <td data-tip={uiText("dashWarningsTip")}>{countButton(a, "warning")}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {aspect === "metrics" && <KpiList onSelect={onSelectElement} />}
      {!validated && <p>Validation has not been run — use the Validate button below.</p>}
      {unverified && (
        <div data-testid="verified-run-unverified-list">
          <h4>{uiText("dashUnverifiedListTitle", { aspect: unverified.aspect, host: metrics?.host ?? host ?? "" })}</h4>
          <ul>
            {unverified.ids.map((id) => (
              <li key={id}>
                <span data-testid="verified-run-unverified-row">
                  <ElementTicker id={id} onSelect={onSelectElement} />
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {drill && (
        <div data-spec-id="CON-034" data-testid="validation-issue-list">
          <h4>{`${drill.aspect}: ${drill.severity}s`}</h4>
          <ul>
            {drillIssues.map((i, k) => (
              <li key={k}>
                <span data-testid="validation-issue-row">
                  <ElementTicker id={i.element_id!} onSelect={onSelectElement} /> — {i.message}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {/* COM-007: validation and metrics are part of this dashboard; an
          issue row opens its element like the drill-down list above.
          SCR-008's one root is ValidationPanel's own; the automatic
          validation (WID-137) and the heat map ride in as its `lead`
          (REQ-101). */}
      <div data-testid="validation-metrics-dashboard">
        {/* WID-032: the metric cards are activatable buttons opening their
            CON-013 report (`onOpenReport` in `validationContent`). */}
        <ValidationPanel onNavigate={onSelectElement} aspect={aspect} {...validationContent} showHeatMap={false}
          lead={
            <>
              <AutoValidationPanel onSelectElement={onSelectElement} />
              {/* WID-060: heat map straight from the shared `run_metrics` result
                  (`metrics` above) — no extra request; a cell opens the tree. */}
              {metrics?.coverage_by_aspect && (
                <CoverageHeatMap
                  aspects={metrics.coverage_by_aspect.filter(
                    (r) => !aspect || r.aspect_id === aspect || r.aspect_name === aspect,
                  )}
                  onAspectClick={validationContent.onNavigateToUncovered}
                />
              )}
            </>
          }
        />
      </div>
    </div>
    </div>
  );
}
