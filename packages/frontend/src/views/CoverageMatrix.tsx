"use client";

/**
 * CoverageMatrix — rows are the top-level requirements of the selected aspect
 * (or of the whole model), seven coverage columns. Values come from the same
 * `coverage_divergence` data the Traceability Matrix Report shows; cell colours
 * are the theme's status colours. Row click selects/opens the requirement, a
 * count cell lists the counted elements, at most 60 rows are shown per page.
 *
 * @implements WID-088, CON-026, CON-038, CON-118
 * @implements COM-1492 — the root marker stays mounted with «no events in this window» when no row has data.
 */
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { computeTooltipPosition } from "@/components/Tooltip";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementList } from "@/mcp/elementList";
import type { ElementSummary } from "@/graph/types";
import { buildCoverageMatrix, COLUMNS, type Column, type Divergence, type Remote } from "./coverageMatrixData";
import { selectOpenDefects, openDefectsTooltip } from "@/graph/openDefects";
import { hasRunSign, ALL_RUN_SIGNS, type RunFacts, type RunSign } from "./runFacts";

export interface CoverageMatrixProps {
  elements: ElementSummary[];
  aspect: string | null;
  onSelect: (id: string) => void;
  /** Run-time facts (run × image); null while the observation window is loading. */
  runFacts?: RunFacts | null;
  runSigns?: ReadonlySet<RunSign>;
}

const PAGE_SIZE = 60;
const LEGEND = [
  { cls: "health-ok", label: "good" },
  { cls: "health-hole", label: "missing" },
  { cls: "health-bug", label: "defects / stale" },
];

/**
 * The matrix of the whole model on the shared element list: its single home is
 * Design × Graph Traces with nothing selected, under the aspect diagram.
 *
 * @implements WID-088
 */
export function ModelCoverageMatrix({ onSelect }: { onSelect: (id: string) => void }) {
  const mcp = useMcp();
  const [elements, setElements] = useState<ElementSummary[] | null>(null);
  useEffect(() => {
    let live = true;
    // A failed list is reported by the aspect diagram above, which reads the same shared fetch.
    fetchElementList<{ elements: ElementSummary[] }>(mcp)
      .then((r) => live && setElements(r.elements ?? []))
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [mcp]);
  return elements ? <CoverageMatrix elements={elements} aspect={null} onSelect={onSelect} /> : null;
}

export function CoverageMatrix({ elements, aspect, onSelect, runFacts, runSigns = ALL_RUN_SIGNS }: CoverageMatrixProps) {
  const mcp = useMcp();
  const [div, setDiv] = useState<Remote<Divergence>>({ state: "loading" });
  const [criteria, setCriteria] = useState<Remote<Record<string, number>>>({ state: "loading" });
  const [page, setPage] = useState(0);
  const [drill, setDrill] = useState<{ title: string; ids: string[]; anchor: HTMLElement } | null>(null);
  const drillRef = useRef<HTMLDivElement>(null);
  // @implements CON-026 — the top-layer popover escapes scrolling ancestors;
  // measure its actual size and keep it inside the viewport on scroll/resize.
  useLayoutEffect(() => {
    const popover = drillRef.current;
    if (!drill || !popover) return;
    popover.showPopover();
    const position = () => {
      const pos = computeTooltipPosition(drill.anchor.getBoundingClientRect(), popover.getBoundingClientRect(), {
        width: window.innerWidth, height: window.innerHeight,
      });
      popover.style.top = `${pos.top}px`;
      popover.style.left = `${pos.left}px`;
    };
    position();
    // Escape and a click outside close the auto popover natively; drop the list with it.
    const onToggle = (ev: Event) => {
      if ((ev as ToggleEvent).newState === "closed") setDrill(null);
    };
    popover.addEventListener("toggle", onToggle);
    window.addEventListener("resize", position);
    window.addEventListener("scroll", position, true);
    return () => {
      popover.removeEventListener("toggle", onToggle);
      window.removeEventListener("resize", position);
      window.removeEventListener("scroll", position, true);
    };
  }, [drill]);
  const titleById = useMemo(() => new Map(elements.map((e) => [e.id, e.title])), [elements]);
  // CON-118: the same selector as the health layer names the counted bug sources.
  const openDefects = useMemo(
    () => selectOpenDefects(elements, elements.flatMap((e) => (e.derived_from ?? []).map((s) => [e.id, s] as [string, string]))),
    [elements],
  );

  useEffect(() => {
    let cancelled = false;
    setDiv({ state: "loading" });
    mcp
      .callToolJson<Partial<Divergence> & { error?: string }>("coverage_divergence", {})
      .then((r) => {
        if (cancelled) return;
        if (r.error) setDiv({ state: "error", message: r.error });
        else setDiv({ state: "ok", data: { dead_paths: r.dead_paths ?? {}, confirmed_without_implements: r.confirmed_without_implements ?? [] } });
      })
      .catch((e) => !cancelled && setDiv({ state: "error", message: String(e?.message ?? e) }));
    return () => {
      cancelled = true;
    };
  }, [mcp]);

  const rows = useMemo(() => buildCoverageMatrix(elements, aspect, div, criteria), [div, criteria, elements, aspect]);
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const currentPage = Math.min(page, pages - 1);
  const visible = rows.slice(currentPage * PAGE_SIZE, (currentPage + 1) * PAGE_SIZE);

  // @implements REQ-392 — only read criteria counted by the shown matrix page.
  const idsKey = useMemo(() => {
    const byId = new Map(elements.map((e) => [e.id, e]));
    const ids = new Set<string>();
    const visit = (id: string) => {
      if (ids.has(id)) return;
      ids.add(id);
      byId.get(id)?.children.forEach(visit);
    };
    rows.slice(currentPage * PAGE_SIZE, (currentPage + 1) * PAGE_SIZE).forEach(({ req }) => visit(req.id));
    return [...ids].sort().join("\n");
  }, [elements, rows, currentPage]);
  useEffect(() => {
    let cancelled = false;
    if (!idsKey) {
      setCriteria({ state: "ok", data: {} });
      return;
    }
    setCriteria({ state: "loading" });
    mcp
      .callToolJson<{ attributes?: Record<string, { acceptance?: unknown[] }> }>("element_attributes", {
        element_ids: idsKey ? idsKey.split("\n") : [],
      })
      .then((r) => {
        if (cancelled) return;
        const counts: Record<string, number> = {};
        for (const [id, a] of Object.entries(r.attributes ?? {})) {
          counts[id] = Array.isArray(a?.acceptance) ? a.acceptance.length : 0;
        }
        setCriteria({ state: "ok", data: counts });
      })
      .catch((e) => !cancelled && setCriteria({ state: "error", message: String(e?.message ?? e) }));
    return () => {
      cancelled = true;
    };
  }, [mcp, idsKey]);

  const goodCol = (c: Column) => c !== "open defects" && c !== "stale paths";

  return (
    <div className="coverage-matrix" data-spec-id="WID-088" data-testid="coverage-matrix">
      <table>
        <thead>
          <tr>
            <th>Requirement</th>
            {COLUMNS.map((c) => (
              <th key={c}>{c}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {visible.map(({ req, cells }) => (
            <tr key={req.id} data-testid="coverage-matrix-row" onClick={() => onSelect(req.id)}>
              <td>
                {req.title || req.id}
                {runFacts?.get(req.id)?.runId && (
                  <a
                    data-testid="coverage-matrix-run-link"
                    href={`?view=runs&element=${encodeURIComponent(runFacts.get(req.id)!.runId!)}`}
                    onClick={(ev) => ev.stopPropagation()}
                  >
                    {" run"}
                  </a>
                )}
              </td>
              {COLUMNS.map((c) => {
                const cell = runFacts === null && goodCol(c) && cells[c].state === "ok"
                  ? { state: "loading" as const }
                  : cells[c];
                if (cell.state !== "ok") {
                  return (
                    <td
                      key={c}
                      className="coverage-matrix-cell"
                      data-testid="coverage-matrix-cell"
                      data-state={cell.state}
                      title={cell.state === "error" ? cell.message : undefined}
                    >
                      {cell.state === "loading" ? "…" : `Error: ${cell.message}`}
                    </td>
                  );
                }
                const n = cell.ids.length;
                const confirmed = !runFacts || !goodCol(c) || cell.ids.some((id) => hasRunSign(runFacts.get(id), runSigns));
                const ok = goodCol(c) ? n > 0 && confirmed : n === 0;
                return (
                  <td
                    key={c}
                    className={`coverage-matrix-cell ${ok ? "health-ok" : goodCol(c) ? "health-hole" : "health-bug"}${n > 0 ? " coverage-matrix-count" : ""}`}
                    data-testid="coverage-matrix-cell"
                    data-state="ok"
                    title={c === "open defects" && n > 0 ? openDefectsTooltip(cell.ids, openDefects) : undefined}
                    onClick={(ev) => {
                      if (n === 0) return;
                      ev.stopPropagation();
                      setDrill({ title: `${req.id}: ${c}`, ids: cell.ids, anchor: ev.currentTarget });
                    }}
                  >
                    {n}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length === 0 && <p data-testid="coverage-matrix-empty">no events in this window</p>}
      {pages > 1 && (
        <div className="coverage-matrix-paging" data-testid="coverage-matrix-paging">
          <button className="toolbar-btn" disabled={currentPage === 0} onClick={() => { setDrill(null); setPage(currentPage - 1); }}>
            Previous
          </button>
          <span>
            {currentPage + 1} / {pages}
          </span>
          <button className="toolbar-btn" disabled={currentPage >= pages - 1} onClick={() => { setDrill(null); setPage(currentPage + 1); }}>
            Next
          </button>
        </div>
      )}
      {drill && (
        <div ref={drillRef} popover="auto" role="dialog" aria-label={drill.title}
          className="coverage-matrix-drill" data-spec-id="CON-026" data-testid="coverage-matrix-drill">
          <strong>{drill.title}</strong>
          <button className="report-button" onClick={() => setDrill(null)}>Close</button>
          <ul>
            {/* @implements CON-038 — one entry per counted link, so one element can repeat. */}
            {drill.ids.map((id, i) => (
              <li key={`${id}:${i}`}>
                <button
                  type="button"
                  className="coverage-matrix-drill-entry"
                  data-testid="coverage-matrix-drill-entry"
                  onClick={() => {
                    setDrill(null);
                    onSelect(id);
                  }}
                >
                  <code>{id}</code>
                  {titleById.get(id) ? ` ${titleById.get(id)}` : ""}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
      <ul className="aspect-treemap-legend" data-testid="coverage-matrix-legend">
        {LEGEND.map((l) => (
          <li key={l.cls}>
            <span className={`aspect-treemap-swatch ${l.cls}`} />
            {l.label}
          </li>
        ))}
      </ul>
    </div>
  );
}
