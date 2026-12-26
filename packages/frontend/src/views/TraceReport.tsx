"use client";

/**
 * TraceReport — the default of the Trace view: a collapsible hierarchical
 * table (aspect → parent → element) with a sort and filter bar. Row click
 * selects the element (which opens its card). Elements changed inside the
 * `?window=` observation window are highlighted, none are hidden. Colours come
 * from the theme variables, so it follows the light and dark themes.
 *
 * @implements WID-116, CON-119, CON-119.load_report_attributes, CON-120, CON-121, CON-122, CON-157, CON-158, CON-162, CON-215, CON-216, REQ-192
 * @implements COM-014 — shared report styles; only tree indentation is computed per row.
 */
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import type { ElementSummary } from "@/graph/types";
import { selectOpenDefects, openDefectsTooltip } from "@/graph/openDefects";
import {
  buildTraceReport,
  formatCopyShare,
  formatCriteriaCheckStatus,
  formatObservedShare,
  isReleased,
  OBSERVED_SHARE_KIND,
  parseDuplicationReport,
  parseObservedShare,
  reportAge,
  requirementProofOf,
  type DuplicationModuleSummary,
  type DuplicationReportData,
  type ObservedShareSummary,
  type SortKey,
  type TraceFacts,
  type TraceFilters,
  type TraceGroup,
  type TraceRow,
} from "./traceReportData";
import { useMcp } from "@/mcp/McpContext";
import { windowSince } from "./runFacts";
import { readWithDeadline } from "@/mcp/readDeadline";
import type { Remote } from "./coverageMatrixData";
import { buildSourceChecklist } from "./sourceChecklistModel";
import { SourceCountsLine } from "./SourceChecklist";
import { readSharedFilters, writeSharedFilters } from "./traceSharedFilters";

export interface TraceReportProps {
  elements: ElementSummary[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  /** `?window=` value (`24h|7d|4w`); omitted = nothing highlighted. */
  window?: string;
}

const COLS: Array<{ key: SortKey; label: string }> = [
  { key: "status", label: "Status" },
  { key: "delivery", label: "Delivery" },
  { key: "openDefects", label: "Open defects" },
  { key: "implementedBy", label: "Implemented by" },
  { key: "criteriaPassed", label: "Tested" },
  { key: "suspectLinks", label: "Suspect links" },
  { key: "stalePaths", label: "Stale paths" },
  { key: "age", label: "Age" },
];

const uniq = (xs: string[]) => [...new Set(xs)].sort();

const BASE_REPORT_DEADLINE_MS = 3_000;
const LARGE_MODEL_ELEMENT_THRESHOLD = 500;
const MIN_LARGE_MODEL_DEADLINE_MS = 15_000;
const MAX_REPORT_DEADLINE_MS = 60_000;
const DEADLINE_MS_PER_ELEMENT = 4;

// @implements CON-119, CON-119.load_report_attributes
export function reportReadDeadlineMs(elementCount: number): number {
  if (elementCount <= LARGE_MODEL_ELEMENT_THRESHOLD) return BASE_REPORT_DEADLINE_MS;
  return Math.min(
    MAX_REPORT_DEADLINE_MS,
    Math.max(MIN_LARGE_MODEL_DEADLINE_MS, BASE_REPORT_DEADLINE_MS + elementCount * DEADLINE_MS_PER_ELEMENT),
  );
}

export interface ReportAttributesClient {
  callToolJson<T = unknown>(toolName: string, args: Record<string, unknown>): Promise<T>;
}

/**
 * Load element attributes for the Trace report columns (COLS), reusing any
 * preloaded summary attributes on initial mount and extending the RPC deadline
 * on large models so delivery state, release state, and acceptance criteria
 * load without hitting the 3 s small-model cutoff.
 *
 * @implements CON-119, CON-119.load_report_attributes
 */
export async function load_report_attributes(
  mcp: ReportAttributesClient,
  elements: readonly (string | Pick<ElementSummary, "id" | "attributes">)[],
  options?: { forceReload?: boolean },
): Promise<Record<string, Record<string, unknown>>> {
  const preloaded: Record<string, Record<string, unknown>> = {};
  const missingIds: string[] = [];
  for (const entry of elements) {
    if (typeof entry === "string") {
      missingIds.push(entry);
    } else if (!options?.forceReload && entry.attributes !== undefined) {
      preloaded[entry.id] = entry.attributes;
    } else {
      missingIds.push(entry.id);
    }
  }
  const elementIds = uniq(missingIds);
  if (elementIds.length === 0) {
    return preloaded;
  }
  const r = await readWithDeadline(
    mcp.callToolJson<{ attributes?: Record<string, Record<string, unknown>>; error?: string }>(
      "element_attributes",
      { element_ids: elementIds },
    ),
    "Acceptance criteria",
    reportReadDeadlineMs(elements.length),
  );
  if (r?.error || !r?.attributes) {
    throw new Error(r?.error ?? "No element attributes returned");
  }
  return Object.keys(preloaded).length > 0 ? { ...preloaded, ...r.attributes } : r.attributes;
}

/** @implements CON-119, CON-119.load_report_attributes — Age uses list_all_elements.file_modified without a journal query. */
export function TraceReport({ elements, selectedId, onSelect, window: win }: TraceReportProps) {
  const [filters, setFilters] = useState<TraceFilters>(() => readSharedFilters());
  const [sort, setSort] = useState<{ key: SortKey; dir: "asc" | "desc" } | undefined>();
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [reload, setReload] = useState(0);

  const mcp = useMcp();
  const elementsRef = useRef(elements);
  elementsRef.current = elements;
  const [attributes, setAttributes] = useState<Remote<Record<string, Record<string, unknown>>>>({ state: "loading" });
  const [attributesSettledReload, setAttributesSettledReload] = useState<number | null>(null);
  const [observedShare, setObservedShare] = useState<Remote<ObservedShareSummary | null>>({ state: "loading" });
  const [duplication, setDuplication] = useState<Remote<DuplicationReportData | null>>({ state: "loading" });
  const idsKey = useMemo(() => elements.map((e) => e.id).sort().join("\n"), [elements]);
  const elementCount = useMemo(() => (idsKey ? idsKey.split("\n").length : 0), [idsKey]);
  const isLargeModel = elementCount > LARGE_MODEL_ELEMENT_THRESHOLD;
  const reportDeadlineMs = reportReadDeadlineMs(elementCount);
  const attributesSettled = !isLargeModel || attributesSettledReload === reload;

  useEffect(() => {
    let live = true;
    setAttributes({ state: "loading" });
    load_report_attributes(mcp, elementsRef.current, { forceReload: reload > 0 })
      .then((data) => {
        if (live) {
          setAttributes({ state: "ok", data });
          setAttributesSettledReload(reload);
        }
      })
      .catch((e) => {
        if (live) {
          setAttributes({ state: "error", message: String(e?.message ?? e) });
          setAttributesSettledReload(reload);
        }
      });
    return () => { live = false; };
  }, [mcp, idsKey, reload]);

  // @implements CON-162 — read the latest journaled live-signal observed share once per load/retry.
  useEffect(() => {
    let live = true;
    setObservedShare({ state: "loading" });
    readWithDeadline(
      mcp.callToolJson<{ events?: Array<{ ts?: string; payload?: Record<string, unknown> }>; error?: string }>(
        "journal_query",
        { kinds: [OBSERVED_SHARE_KIND], order: "desc", limit: 1 },
      ),
      "Observed live share",
      reportDeadlineMs,
    )
      .then((r) => {
        if (r?.error) throw new Error(r.error);
        if (live) setObservedShare({ state: "ok", data: parseObservedShare(r?.events) });
      })
      .catch((e) => live && setObservedShare({ state: "error", message: String(e?.message ?? e) }));
    return () => { live = false; };
  }, [mcp, reload, reportDeadlineMs]);

  // @implements CON-215 — load project/module duplication metrics and text report once per load/retry.
  useEffect(() => {
    if (!attributesSettled) return;
    let live = true;
    setDuplication({ state: "loading" });
    readWithDeadline(
      mcp.callToolJson<Record<string, unknown> & { error?: string }>("duplication_report", {}),
      "Duplication metrics",
      reportDeadlineMs,
    )
      .then((r) => {
        if (r?.error) throw new Error(r.error);
        if (live) setDuplication({ state: "ok", data: parseDuplicationReport(r) });
      })
      .catch((e) => live && setDuplication({ state: "error", message: String(e?.message ?? e) }));
    return () => { live = false; };
  }, [mcp, reload, attributesSettled, reportDeadlineMs]);

  const missingAttributes = useMemo(
    () => new Set(attributes.state === "ok" ? elements.filter((e) => !attributes.data[e.id]).map((e) => e.id) : []),
    [elements, attributes],
  );
  const attributesReady = attributes.state === "ok" && missingAttributes.size === 0;
  const attributeIssue = attributes.state === "loading" ? "Loading element attributes…"
    : attributes.state === "error" ? `${attributes.message}. Retry report data.`
    : "Element attributes missing. Retry report data.";
  // Attribute-dependent filters cannot claim a count from missing facts.
  const filterIssue = !attributesReady && (filters.delivery || filters.onlyUncovered)
    ? `Cannot apply ${[filters.delivery && "delivery", filters.onlyUncovered && "no acceptance criteria"].filter(Boolean).join(" and ")} filter: ${attributeIssue}`
    : null;

  const facts = useMemo<TraceFacts>(() => {
    const implementedBy: Record<string, number> = {};
    const criteria: TraceFacts["criteria"] = {};
    const changedAt: Record<string, string> = {};
    for (const e of elements) {
      for (const r of e.relationships?.implements ?? []) implementedBy[r.target] = (implementedBy[r.target] ?? 0) + 1;
      const attrs = attributes.state === "ok" ? attributes.data[e.id] : undefined;
      const total = Array.isArray(attrs?.acceptance) ? attrs.acceptance.length : 0;
      // CON-119: passed when status is tested or confirmed, or delivery is released.
      // "% released" (isReleased) is unchanged: tested is not confirmed live.
      const passed = e.status === "tested" || e.status === "confirmed" || attrs?.delivery_state === "released";
      criteria[e.id] = [passed ? total : 0, total];
      if (e.file_modified) changedAt[e.id] = e.file_modified;
    }
    return { criteria, lastVerify: {}, deadPaths: {}, implementedBy, changedAt };
  }, [elements, attributes]);

  const order = useMemo(() => uniq(elements.map((e) => e.aspect)), [elements]);
  const reportElements = useMemo(() => elements.map((e) => ({
    ...e,
    attributes: attributes.state === "ok" ? attributes.data[e.id] : undefined,
  })), [elements, attributes]);
  const open = useMemo(
    () =>
      selectOpenDefects(
        elements,
        elements.flatMap((e) => (e.derived_from ?? []).map((s) => [e.id, s] as [string, string])),
      ),
    [elements],
  );
  const tree = useMemo(
    () =>
      buildTraceReport(reportElements, facts, {
        methodologyOrder: order,
        filters,
        sort,
        window: win ? windowSince(win) : undefined,
      }),
    [reportElements, facts, order, filters, sort, win],
  );

  // CON-158: per-source counts shown on the rows of the sources aspect.
  const sourceChecklists = useMemo(() => {
    const data = attributes.state === "ok" ? attributes.data : {};
    return elements.filter((e) => e.aspect === "sources").map((e) => buildSourceChecklist(e.id, elements, data));
  }, [elements, attributes]);
  const checklistBySource = useMemo(() => new Map(sourceChecklists.map((c) => [c.sourceId, c])), [sourceChecklists]);

  const toggle = (key: string) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (!next.delete(key)) next.add(key);
      return next;
    });
  const setF = (patch: TraceFilters) => {
    setFilters((f) => ({ ...f, ...patch }));
    if ("relType" in patch || "onlyUncovered" in patch) {
      writeSharedFilters({
        ...("relType" in patch ? { relType: patch.relType } : {}),
        ...("onlyUncovered" in patch ? { onlyUncovered: patch.onlyUncovered || undefined } : {}),
      });
    }
  };
  const sortBy = (key: SortKey) =>
    setSort((s) => (s?.key === key ? { key, dir: s.dir === "asc" ? "desc" : "asc" } : { key, dir: "asc" }));

  const renderRow = (r: TraceRow, depth: number) => (
    <tr
      key={r.id}
      className="trace-report-row"
      data-testid="trace-report-row"
      data-element-id={r.id}
      data-changed={r.changed ? "true" : undefined}
      aria-selected={r.id === selectedId}
      onClick={() => onSelect(r.id)}
    >
      <td>
        <span style={{ paddingLeft: depth * 16 }}>
          {r.id}
          {attributes.state === "ok" && checklistBySource.has(r.id) && <>{" "}· <SourceCountsLine checklist={checklistBySource.get(r.id)!} /></>}
        </span>
      </td>
      <td>{r.status}</td>
      <td>{attributes.state === "loading" ? "Loading delivery…" : attributes.state === "error" || missingAttributes.has(r.id) ? `Cannot load delivery: ${attributeIssue}` : r.delivery}</td>
      <td title={openDefectsTooltip(r.openDefects, open)}>{r.openDefects.length}</td>
      {renderImportedRequirementProof(r, attributes, missingAttributes, attributeIssue)}
      <td>{r.suspectLinks}</td>
      <td>{r.stalePaths.length}</td>
      <td title={r.changedAt ? `Last element change: ${r.changedAt}` : undefined}>
        {r.changedAt ? reportAge(r.changedAt) : "No recorded change time"}
      </td>
    </tr>
  );

  const hasMissingAttributes = (n: TraceGroup | TraceRow): boolean =>
    n.kind === "element" ? missingAttributes.has(n.id) : n.children.some(hasMissingAttributes);

  const summary = useMemo(() => {
    const rows = new Map<string, TraceRow>();
    const walk = (n: TraceGroup | TraceRow) => {
      if (n.kind === "element") rows.set(n.id, n);
      else n.children.forEach(walk);
    };
    tree.forEach(walk);
    const all = [...rows.values()];
    return {
      total: all.length,
      releasedPct: all.length ? Math.round((all.filter(isReleased).length / all.length) * 100) : 0,
      untested: all.filter((r) => r.criteriaTotal === 0).length,
      defects: new Set(all.flatMap((r) => r.openDefects)).size,
    };
  }, [tree]);
  const chips = ([
    ["status", filters.status && `status: ${filters.status}`],
    ["delivery", filters.delivery && `delivery: ${filters.delivery}`],
    ["relType", filters.relType && `relation: ${filters.relType}`],
    ["onlyOpenDefects", filters.onlyOpenDefects && "open defects"],
    ["onlyUncovered", filters.onlyUncovered && "no acceptance criteria"],
    ["onlyUnobservedTested", filters.onlyUnobservedTested && "live signal unobserved"],
  ] as const).filter(([, l]) => l).map(([key, label]) => ({ key, label: label as string }));

  const renderNode = (n: TraceGroup | TraceRow, depth: number): React.ReactNode => {
    if (n.kind === "element") return renderRow(n, depth);
    const [head] = n.children;
    const isOpen = !collapsed.has(n.key);
    const label = head && head.kind === "element" && head.id === n.key ? head.id : n.key;
    return (
      <Fragment key={n.key}>
        <tr key={n.key} className="trace-report-group" data-testid="trace-report-group" data-group-key={n.key}>
          <td>
            <span style={{ paddingLeft: depth * 16 }}>
              <button
                className="report-table-action trace-report-expand"
                aria-expanded={isOpen}
                aria-label={`${isOpen ? "Collapse" : "Expand"} ${label}`}
                onClick={() => toggle(n.key)}
              >
                {isOpen ? "▾" : "▸"}
              </button>
              {label}
            </span>
          </td>
          <td colSpan={8}>
            {n.count} elements · {attributes.state === "loading" ? "Loading release state…" : attributes.state === "error" || hasMissingAttributes(n) ? `Cannot load release state: ${attributeIssue}` : `${n.releasedPct}% released`} · {n.openDefects} open defects
          </td>
        </tr>
        {isOpen && n.children.map((c) => renderNode(c, depth + 1))}
      </Fragment>
    );
  };

  const sel = (label: string, value: string | undefined, opts: string[], onChange: (v?: string) => void, disabled = false) => (
    <select aria-label={label} value={value ?? ""} onChange={(e) => onChange(e.target.value || undefined)} disabled={disabled}>
      <option value="">{label}: all</option>
      {/* Keep the active filter visible while its options are being reloaded or cannot be read. */}
      {uniq(value ? [...opts, value] : opts).map((o) => (
        <option key={o} value={o}>
          {o}
        </option>
      ))}
    </select>
  );

  return (
    <div
      className="trace-report"
      data-testid="trace-report"
      data-spec-id="WID-116"
      style={{ color: "var(--text-primary, inherit)", background: "var(--bg-primary, transparent)", overflow: "auto" }}
    >
      {/* @implements COM-014.apply_report_styles — the report carries the shared section heading. */}
      <h3 className="report-section-title" style={{ margin: "8px 8px 0" }}>Report</h3>
      <div className="report-controls" data-testid="trace-report-bar" style={{ padding: 8 }}>
        {sel("Status", filters.status, uniq(elements.map((e) => e.status)), (v) => setF({ status: v }))}
        {sel(
          "Delivery", filters.delivery,
          uniq(reportElements.map((e) => String(e.attributes?.delivery_state ?? e.status))),
          (v) => setF({ delivery: v }), !attributesReady,
        )}
        {sel("Relation", filters.relType, uniq(elements.flatMap((e) => Object.keys(e.relationships ?? {}))), (v) =>
          setF({ relType: v }),
        )}
        <label>
          <input
            type="checkbox"
            checked={!!filters.onlyOpenDefects}
            onChange={(e) => setF({ onlyOpenDefects: e.target.checked })}
          />{" "}
          Open defects
        </label>
        <label>
          <input
            type="checkbox"
            checked={!!filters.onlyUncovered}
            disabled={!attributesReady}
            onChange={(e) => setF({ onlyUncovered: e.target.checked })}
          />{" "}
          Uncovered
        </label>
        <button className="report-button" onClick={() => setReload((n) => n + 1)}>Retry report data</button>
        {/* @implements WID-116, CON-162 — all filtering controls stay in the bar immediately above the table. */}
        <div className="report-summary" data-testid="report-summary" data-spec-id="CON-162">
          {summary.total === 0 ? <span>No elements</span> : attributesReady ? (
            <>
              <button data-testid="report-summary-released" onClick={() => setF({ delivery: "released" })}>{summary.releasedPct}% released</button>
              {observedShare.state === "loading" ? (
                <span className="report-count" data-testid="report-summary-observed-loading">Loading observed share…</span>
              ) : observedShare.state === "error" ? (
                <span className="report-count" data-testid="report-summary-observed-error">Cannot load observed share: {observedShare.message}</span>
              ) : (
                <button
                  data-testid="report-summary-observed"
                  onClick={() => setF({ onlyUnobservedTested: true })}
                  title={observedShare.data?.ts
                    ? `Journaled ${observedShare.data.ts}. Filter to tested elements whose live signal has not been observed yet.`
                    : "Filter to tested elements whose live signal has not been observed yet."}
                >
                  {observedShare.data ? formatObservedShare(observedShare.data) : "Observed live: no data yet"}
                </button>
              )}
              <button data-testid="report-summary-untested" onClick={() => setF({ onlyUncovered: true })}>{summary.untested} without tests</button>
              <button data-testid="report-summary-defects" onClick={() => setF({ onlyOpenDefects: true })}>{summary.defects} open defects</button>
            </>
          ) : <span className="report-count">{attributes.state === "loading" ? "Loading release state…" : attributeIssue}</span>}
        </div>
        <div className="report-chips" data-testid="report-chips">
          {chips.map((c) => (
            <span key={c.key} className="report-chip" data-testid="report-chip" data-chip={c.key}>
              {c.label}
              <button aria-label={`Remove filter ${c.label}`} onClick={() => setF({ [c.key]: undefined })}>×</button>
            </span>
          ))}
        </div>
        <span className="report-count" data-testid="report-count" data-count={filterIssue ? undefined : summary.total}>
          {filterIssue ?? `${summary.total} of ${elements.length} elements`}
        </span>
      </div>
      <table className="report-table" data-spec-id="CON-119">
        <thead>
          <tr>
            <th>
              <button className="report-table-action" onClick={() => sortBy("id")}>
                Element
              </button>
            </th>
            {COLS.map((c) => (
              <th key={c.key}>
                <button
                  data-sort-key={c.key}
                  className="report-table-action"
                  onClick={() => sortBy(c.key)}
                >
                  {c.label}
                  {sort?.key === c.key ? (sort.dir === "asc" ? " ▲" : " ▼") : ""}
                </button>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>{!filterIssue && tree.map((g) => renderNode(g, 0))}</tbody>
      </table>
      {renderDuplicationMetrics(elements, duplication)}
    </div>
  );
}

// @implements CON-216, CON-216.render_imported_requirement_proof
function renderImportedRequirementProof(
  r: TraceRow,
  attributes: Remote<Record<string, Record<string, unknown>>>,
  missingAttributes: ReadonlySet<string>,
  attributeIssue: string,
) {
  const proof = requirementProofOf(r);
  const criteriaReady = attributes.state === "ok" && !missingAttributes.has(r.id);
  const criteriaText =
    attributes.state === "loading"
      ? "Loading criteria…"
      : !criteriaReady
        ? `Cannot load criteria: ${attributeIssue}`
        : formatCriteriaCheckStatus(r);
  return (
    <>
      <td
        data-spec-id="CON-216"
        data-proof-linked={proof.hasCodeLink ? "true" : "false"}
      >
        {proof.implementedBy}
      </td>
      <td
        data-proof-check={criteriaReady ? proof.checkState : undefined}
        title="Acceptance criteria; confirmed means implementation and tests passed."
      >
        {criteriaText}
      </td>
    </>
  );
}

// @implements CON-215, CON-215.render_duplication_metrics, COM-014
function renderDuplicationMetrics(
  elements: ElementSummary[],
  duplication: Remote<DuplicationReportData | null>,
) {
  if (duplication.state !== "ok" || !duplication.data) return null;
  const dup = duplication.data;
  const byModuleId = new Map<string, DuplicationModuleSummary>(
    dup.modules.map((m) => [m.module_id, m]),
  );
  for (const el of elements) {
    if (el.aspect === "modules" && el.element_type === "module" && el.status !== "deprecated" && !byModuleId.has(el.id)) {
      byModuleId.set(el.id, {
        module_id: el.id,
        title: el.title,
        copy_share: 0,
        multi_place_rule_count: 0,
        conflict_count: 0,
      });
    }
  }
  const modules = [...byModuleId.values()].sort((a, b) => a.module_id.localeCompare(b.module_id));

  return (
    <section className="trace-duplication-section" data-testid="duplication-metrics" data-spec-id="CON-215">
      <h3 className="report-section-title" style={{ margin: "12px 8px 0" }}>Duplication</h3>
      <div className="report-controls" data-testid="duplication-project-summary" style={{ padding: 8 }}>
        <div className="report-summary">
          <span className="report-count" data-testid="duplication-project-copy-share">
            {formatCopyShare(dup.project.copy_share)} copy share
          </span>
          <span className="report-count" data-testid="duplication-project-rules">
            {dup.project.multi_place_rule_count} multi-place rules
          </span>
          <span className="report-count" data-testid="duplication-project-conflicts">
            {dup.project.conflict_count} conflicts
          </span>
        </div>
      </div>
      <table className="report-table" data-testid="duplication-modules-table">
        <thead>
          <tr>
            <th>Module</th>
            <th>Copy share</th>
            <th>Multi-place rules</th>
            <th>Conflicts</th>
          </tr>
        </thead>
        <tbody>
          {modules.length === 0 ? (
            <tr data-testid="duplication-module-empty">
              <td colSpan={4}>No modules</td>
            </tr>
          ) : (
            modules.map((m) => (
              <tr key={m.module_id} data-testid="duplication-module-row" data-module-id={m.module_id}>
                <td>{m.title ? `${m.module_id} · ${m.title}` : m.module_id}</td>
                <td>{formatCopyShare(m.copy_share)}</td>
                <td>{m.multi_place_rule_count}</td>
                <td>{m.conflict_count}</td>
              </tr>
            ))
          )}
        </tbody>
      </table>
      <pre className="duplication-text-report" data-testid="duplication-text-report" style={{ margin: 8, whiteSpace: "pre-wrap" }}>
        {dup.text_report}
      </pre>
    </section>
  );
}
