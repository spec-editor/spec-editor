/**
 * Traces with nothing selected: one stacked bar per aspect.
 *
 * @implements REQ-073 — the page reads code bindings in one batched call, within the MCP call budget.
 * @implements REQ-405 — every legend colour is distinct per relation kind and no legend entry or tooltip shows 0.
 * @implements WID-077 — with nothing selected Traces shows this chart instead of an element graph.
 * @implements WID-135 — one stacked bar per aspect in methodology order; segments are relationship types, elements lacking a required link form a red segment apart; legend, a hover tooltip (the shared `data-tip` layer) with type and count, a fixed colour per type.
 * @implements CON-164 — a click on a legend entry selects that link type (missing link included) and dims the other segments in every bar; a second click or Escape clears it, a click on another entry moves it.
 * @implements CON-165 — while a legend type is selected the table lists that type's elements across all aspects with the WID-136 columns, sorting and row click.
 * @implements CON-166 — legend entries are toggle buttons: pointer cursor, hover style, keyboard focus, Enter/Space, aria-pressed.
 * @implements CON-167 — created at / last modified at cells go through the shared `formatWhen` (CON-127) with the raw ISO and the relative age in the tooltip; the sort compares timestamps, not the shown text.
 * @implements WID-136 — a click on a segment lists its elements in a sortable table (id, title, created at, last modified at) below the chart; a row click opens the element in the right panel through the shared inspector and the table stays as it was.
 */
import { useEffect, useMemo, useState } from "react";
import { McpClient, getMcpUrl } from "@/mcp/McpClient";
import { fetchElementList } from "@/mcp/elementList";
import { fetchMethodology } from "@/mcp/methodologyStore";
import { ElementDetail } from "@/components/ElementDetail";
import { RightDetailPanel } from "@/layout/RightDetailPanel";
import { LoadingState } from "@/components/ui";
import { formatWhen, whenTitle } from "@/views/board/DeliveryColumns";

interface DiagramElement {
  id: string;
  title?: string;
  aspect: string;
  status?: string;
  parent?: string | null;
  derived_from?: string[];
  file_created?: string;
  file_modified?: string;
  relationships?: Record<string, { target: string }[]>;
}

export const MISSING = "missing";

export interface Segment {
  /** Relationship type, or `MISSING` for elements lacking a required link. */
  type: string;
  ids: string[];
}

export interface AspectBar {
  aspect: string;
  title: string;
  total: number;
  segments: Segment[];
}

export interface AspectChartModel {
  bars: AspectBar[];
  /** Every relationship type in the chart, sorted: the colour index is stable across bars. */
  types: string[];
}

export const IMPLEMENTATION = "implementation";

interface RelType { name: string; source_aspects: string[]; target_aspects: string[] }

/**
 * Ids of elements with a missing link.
 *
 * @implements WID-135 — an `@implements` code binding counts as a link to Implementation (Code);
 * the expected neighbour aspects come from the methodology's `source_aspects`/`target_aspects`;
 * an element is missing a link only when it has neither a declared cross-aspect relationship
 * nor a code binding.
 */
export function findMissingLinks(
  all: DiagramElement[],
  relTypes: RelType[],
  codeBound: ReadonlySet<string>,
): Set<string> {
  const byId = new Map(all.map((e) => [e.id, e]));
  const linkedAspects = new Map<string, Set<string>>(all.map((e) => [e.id, new Set<string>()]));
  for (const e of all) {
    for (const entries of Object.values(e.relationships ?? {})) {
      for (const r of entries) {
        const t = byId.get(r.target);
        if (!t || t.aspect === e.aspect) continue;
        linkedAspects.get(e.id)!.add(t.aspect);
        linkedAspects.get(t.id)!.add(e.aspect);
      }
    }
  }
  const missing = new Set<string>();
  for (const e of all) {
    const expected = new Set<string>();
    for (const rt of relTypes) {
      if (rt.source_aspects.includes(e.aspect)) rt.target_aspects.forEach((a) => expected.add(a));
      if (rt.target_aspects.includes(e.aspect)) rt.source_aspects.forEach((a) => expected.add(a));
    }
    expected.delete(e.aspect);
    if (codeBound.has(e.id)) linkedAspects.get(e.id)!.add(IMPLEMENTATION);
    if (expected.size > 0 && linkedAspects.get(e.id)!.size === 0) missing.add(e.id);
  }
  return missing;
}

export function buildAspectChart(
  order: { name: string; title: string }[],
  all: DiagramElement[],
  relTypes: RelType[] = [],
  codeBound: ReadonlySet<string> = new Set(),
): AspectChartModel {
  const names = order.filter((a) => a.name !== "sources");
  const live = all.filter((e) => e.status !== "deprecated" && names.some((a) => a.name === e.aspect));
  const byId = new Map(live.map((e) => [e.id, e]));
  const typesOf = new Map<string, Set<string>>(live.map((e) => [e.id, new Set<string>()]));
  for (const e of live) {
    for (const [type, entries] of Object.entries(e.relationships ?? {})) {
      for (const r of entries) {
        if (!byId.has(r.target) || r.target === e.id) continue;
        typesOf.get(e.id)!.add(type);
        typesOf.get(r.target)!.add(type);
      }
    }
  }
  const missing = findMissingLinks(live, relTypes, codeBound);
  const allTypes = [...new Set([...typesOf.values()].flatMap((s) => [...s]))].sort();
  const types = allTypes.filter((type) => live.some((e) => names.some((a) => a.name === e.aspect) && typesOf.get(e.id)!.has(type)));
  const bars = names.map((a): AspectBar => {
    const members = live.filter((e) => e.aspect === a.name);
    const segments: Segment[] = types
      .map((type) => ({ type, ids: members.filter((e) => typesOf.get(e.id)!.has(type)).map((e) => e.id) }))
      .filter((s) => s.ids.length > 0);
    const lacking = members.filter((e) => missing.has(e.id));
    if (lacking.length) segments.push({ type: MISSING, ids: lacking.map((e) => e.id) });
    return { aspect: a.name, title: a.title, total: members.length, segments };
  });
  return { bars, types };
}

/** @implements REQ-405 — one distinct, contrasting colour per relation kind; beyond the fixed palette hues are spread by the golden angle, so colours never repeat. */
const PALETTE = Array.from({ length: 10 }, (_, i) => `var(--trace-type-${i})`);
const MISSING_COLOR = "var(--trace-type-missing)";
const typeColor = (types: string[], type: string) => {
  if (type === MISSING) return MISSING_COLOR;
  const i = types.indexOf(type);
  return i < PALETTE.length ? PALETTE[i] : `hsl(${Math.round(((i - PALETTE.length) * 137.508 + 200) % 360)} 65% ${i % 2 ? 38 : 50}%)`;
};
const segmentLabel = (type: string) => (type === MISSING ? "missing link" : type);

/** @implements CON-167 — orders two date cells by timestamp value, not by the shown text; non-timestamps fall back to a text compare. */
export function compareWhen(x: string, y: string): number {
  const tx = Date.parse(x);
  const ty = Date.parse(y);
  if (!Number.isNaN(tx) && !Number.isNaN(ty)) return tx - ty;
  return x.localeCompare(y, undefined, { numeric: true });
}

type Column = "id" | "title" | "created" | "modified";
const COLUMNS: { key: Column; label: string }[] = [
  { key: "id", label: "id" },
  { key: "title", label: "title" },
  { key: "created", label: "created at" },
  { key: "modified", label: "last modified at" },
];

interface Picked { aspect: string; type: string }

export function TraceAspectDiagram(_props: { onSelect?: (id: string) => void } = {}) {
  const [data, setData] = useState<{ order: { name: string; title: string }[]; all: DiagramElement[]; rels: RelType[] } | null>(null);
  const [bound, setBound] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [pick, setPick] = useState<Picked | null>(null);
  const [legendType, setLegendType] = useState<string | null>(null);
  const [sort, setSort] = useState<{ column: Column; dir: 1 | -1 }>({ column: "id", dir: 1 });
  const [inspected, setInspected] = useState<string | null>(null);
  const [times, setTimes] = useState<Record<string, { created: string; modified: string }>>({});

  useEffect(() => {
    let live = true;
    const mcp = new McpClient(getMcpUrl());
    Promise.all([fetchMethodology(mcp), fetchElementList<{ elements?: DiagramElement[] } | DiagramElement[]>(mcp)])
      .then(([m, list]) => {
        if (!live) return;
        const all = Array.isArray(list) ? list : list.elements ?? [];
        setData({ order: m.aspects, all, rels: m.aspects.flatMap((a) => a.relationship_types ?? []) });
        // REQ-073: one batched code_bindings read for all elements (never one per element); a failed read leaves them unbound.
        mcp
          .callToolJson<{ by_element?: Record<string, { bindings?: unknown[] }> }>("code_bindings", { element_ids: all.map((e) => e.id) })
          .then((r) => live && setBound(new Set(Object.entries(r.by_element ?? {}).filter(([, v]) => v.bindings?.length).map(([id]) => id))))
          .catch(() => undefined);
      })
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : String(e)));
    return () => { live = false; };
  }, []);

  // The element list carries no times: the first and last element/changed event of each element give them.
  useEffect(() => {
    let live = true;
    const mcp = new McpClient(getMcpUrl());
    mcp
      .callToolJson<{ events?: { ts?: string; elements?: string[] }[] }>("journal_query", { kinds: ["element/changed"], order: "asc", limit: 5000 })
      .then((r) => {
        if (!live) return;
        const at: Record<string, { created: string; modified: string }> = {};
        for (const ev of r.events ?? []) for (const id of ev.elements ?? []) if (ev.ts) at[id] = { created: at[id]?.created ?? ev.ts, modified: ev.ts };
        setTimes(at);
      })
      .catch(() => undefined);
    return () => { live = false; };
  }, []);

  useEffect(() => {
    if (!legendType) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setLegendType(null); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [legendType]);

  const model = useMemo(() => (data ? buildAspectChart(data.order, data.all, data.rels, bound) : null), [data, bound]);
  const titles = useMemo(() => new Map((data?.all ?? []).map((e) => [e.id, e.title ?? ""])), [data]);
  const fileDates = useMemo(
    () => new Map((data?.all ?? []).map((e) => [e.id, { created: e.file_created ?? "", modified: e.file_modified ?? "" }])),
    [data],
  );
  if (error) return <p className="error-state" role="alert" data-testid="traces-aspect-error">Could not load the aspect chart: {error}</p>;
  if (!model || !data) return <LoadingState message="Loading aspect chart…" />;

  const stackOf = (b: AspectBar) => Math.max(1, b.segments.reduce((n, s) => n + s.ids.length, 0));
  const legend = [...model.types, ...(model.bars.some((b) => b.segments.some((s) => s.type === MISSING)) ? [MISSING] : [])];
  const segment = pick ? model.bars.find((b) => b.aspect === pick.aspect)?.segments.find((s) => s.type === pick.type) : undefined;
  const dateOf = (id: string, c: "created" | "modified") => times[id]?.[c] ?? fileDates.get(id)?.[c] ?? "";
  const value = (id: string, c: Column) => (c === "id" ? id : c === "title" ? titles.get(id) ?? "" : dateOf(id, c));
  const legendIds = legendType ? [...new Set(model.bars.flatMap((b) => b.segments.filter((s) => s.type === legendType).flatMap((s) => s.ids)))] : null;
  const tableIds = legendIds ?? segment?.ids ?? [];
  const compare = (a: string, b: string, c: Column) => {
    const x = value(a, c);
    const y = value(b, c);
    return c === "created" || c === "modified" ? compareWhen(x, y) : x.localeCompare(y, undefined, { numeric: true });
  };
  const rows = [...tableIds].sort((a, b) => sort.dir * compare(a, b, sort.column));
  const sortBy = (column: Column) => setSort((s) => (s.column === column ? { column, dir: (-s.dir) as 1 | -1 } : { column, dir: 1 }));

  return (
    <div data-spec-id="WID-077" data-testid="traces-aspect-diagram" style={{ padding: 24, overflow: "auto" }}>
      <div data-spec-id="WID-135" data-req-id="REQ-405" data-testid="traces-stacked-chart">
        {model.bars.map((bar) => (
          <div key={bar.aspect} data-testid={`traces-bar-${bar.aspect}`} data-total={bar.total} style={{ display: "flex", alignItems: "center", marginBottom: 8 }}>
            <strong style={{ width: 140, flex: "none" }}>{bar.title} ({bar.total})</strong>
            <div style={{ display: "flex", flex: 1, minWidth: 0 }}>
              {bar.segments.map((s) => (
                <button
                  key={s.type}
                  type="button"
                  data-testid={`traces-segment-${bar.aspect}-${s.type}`}
                  data-type={s.type}
                  data-count={s.ids.length}
                  data-dimmed={legendType !== null && s.type !== legendType}
                  data-color={typeColor(model.types, s.type)}
                  aria-pressed={pick?.aspect === bar.aspect && pick.type === s.type}
                  aria-label={`${bar.title}: ${segmentLabel(s.type)}, ${s.ids.length}`}
                  data-tip={`${segmentLabel(s.type)}: ${s.ids.length}`}
                  data-share={Math.round((100 * s.ids.length) / stackOf(bar))}
                  onClick={() => setPick({ aspect: bar.aspect, type: s.type })}
                  style={{ width: `${(100 * s.ids.length) / stackOf(bar)}%`, minWidth: 8, height: 28, padding: 0, border: "1px solid var(--bg-panel)", background: typeColor(model.types, s.type), cursor: "pointer", opacity: legendType && s.type !== legendType ? 0.25 : 1, overflow: "hidden", color: "var(--on-accent)", fontSize: 11, whiteSpace: "nowrap" }}
                >
                  {Math.round((100 * s.ids.length) / stackOf(bar))}%
                </button>
              ))}
            </div>
          </div>
        ))}
        <style>{`.traces-legend-entry:hover{background:var(--bg-input)!important}.traces-legend-entry[aria-pressed="true"]{border-color:currentColor!important;font-weight:600}`}</style>
        <ul data-testid="traces-legend" style={{ display: "flex", flexWrap: "wrap", gap: 16, listStyle: "none", padding: 0, margin: "12px 0" }}>
          {legend.map((type) => (
            <li key={type}>
              <button
                type="button"
                className="traces-legend-entry"
                data-testid={`traces-legend-${type}`}
                data-color={typeColor(model.types, type)}
                aria-pressed={legendType === type}
                onClick={() => setLegendType((t) => (t === type ? null : type))}
                style={{ cursor: "pointer", background: "none", border: "1px solid transparent", borderRadius: 4, padding: "2px 6px", color: "inherit", font: "inherit" }}
              >
                <span style={{ display: "inline-block", width: 12, height: 12, marginRight: 6, background: typeColor(model.types, type) }} />
                {segmentLabel(type)} ({model.bars.reduce((n, b) => n + (b.segments.find((s) => s.type === type)?.ids.length ?? 0), 0)})
              </button>
            </li>
          ))}
        </ul>
      </div>
      {legendType || (pick && segment) ? (
        <div data-spec-id="WID-136" data-testid="traces-segment-table" role="region" aria-label={legendType ? `${segmentLabel(legendType)}: all aspects` : `${segmentLabel(pick!.type)}: ${pick!.aspect}`} style={{ marginTop: 24 }}>
          <strong>{legendType ? `${segmentLabel(legendType)}: all aspects` : `${model.bars.find((b) => b.aspect === pick!.aspect)?.title}: ${segmentLabel(pick!.type)}`}</strong> ({rows.length})
          <style>{`.traces-sort:hover{background:var(--bg-input)!important;text-decoration:underline}.traces-row:hover{background:var(--bg-panel)}`}</style>
          <table data-spec-id={legendType ? "CON-165" : undefined} style={{ width: "100%", marginTop: 8, borderCollapse: "collapse" }}>
            <thead>
              <tr>
                {COLUMNS.map((c) => (
                  <th key={c.key} aria-sort={sort.column === c.key ? (sort.dir === 1 ? "ascending" : "descending") : "none"} style={{ textAlign: "left" }}>
                    <button type="button" className="traces-sort" data-testid={`traces-sort-${c.key}`} onClick={() => sortBy(c.key)} style={{ background: "none", border: "none", color: "var(--text)", cursor: "pointer", font: "inherit", fontWeight: 600 }}>
                      {c.label}{sort.column === c.key ? (sort.dir === 1 ? " ▲" : " ▼") : " ⇅"}
                    </button>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((id) => (
                <tr key={id} className="traces-row" data-testid={`traces-row-${id}`} aria-selected={inspected === id} tabIndex={0} onClick={() => setInspected(id)} onKeyDown={(e) => { if (e.key === "Enter") setInspected(id); }} style={{ cursor: "pointer" }}>
                  <td><code>{id}</code></td>
                  <td>{titles.get(id)}</td>
                  <td title={whenTitle(dateOf(id, "created"))} data-testid={`traces-created-${id}`}>{formatWhen(dateOf(id, "created"))}</td>
                  <td title={whenTitle(dateOf(id, "modified"))} data-testid={`traces-modified-${id}`}>{formatWhen(dateOf(id, "modified"))}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p>Click a segment to list its elements.</p>
      )}
      {inspected && (
        <RightDetailPanel>
          <div className="panel-header">
            <span className="panel-header-title">Element Detail</span>
            <button className="panel-close" onClick={() => setInspected(null)} data-tip="Close the Element Detail panel.">✕</button>
          </div>
          <ElementDetail key={inspected} elementId={inspected} onNavigate={setInspected} onClose={() => setInspected(null)} />
        </RightDetailPanel>
      )}
    </div>
  );
}
