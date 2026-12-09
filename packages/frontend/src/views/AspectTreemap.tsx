"use client";

/**
 * AspectTreemap — treemap next to the aspect overview: each rectangle is a
 * top-level element, its area the descendant count, its colour the coverage
 * (health) or the element's own status. Click zooms into the children,
 * breadcrumbs lead back up, the full label is the hover title.
 *
 * @implements WID-083, CON-024, CON-025, REQ-192
 * @implements WID-142
 */
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { uiText } from "@/config/uiPresentation";
import { useMcp } from "@/mcp/McpContext";
import { useCachedMetrics } from "@/mcp/useMetrics";
import { noDataAspects } from "@/graph/aspectHealth";
import { buildAspectOverview } from "@/graph/aspectOverview";
import { missingParts } from "@/graph/aspectHealth";
import type { ElementSummary, GraphModel } from "@/graph/types";
import { TRACE_SCOPE_DESCRIPTION } from "./traceScope";

export interface AspectTreemapProps {
  elements: ElementSummary[];
  model: GraphModel;
  aspect: string | null;
}

type ColorBy = "coverage" | "status";

const COVERAGE_KEYS = ["ok", "affected", "hole", "bug", "violated", "nodata"] as const;
const COLOR_MODES: ColorBy[] = ["coverage", "status"];
const SCALE_SIZE = 8;

export function AspectTreemap({ elements, model, aspect }: AspectTreemapProps) {
  const [path, setPath] = useState<string[]>([]);
  const [colorBy, setColorBy] = useState<ColorBy>("coverage");
  const [prevAspect, setPrevAspect] = useState(aspect);
  if (prevAspect !== aspect) {
    setPrevAspect(aspect);
    setPath([]);
  }
  const parent = path.length ? path[path.length - 1] : null;
  const { metrics } = useCachedMetrics(useMcp());
  const noData = useMemo(() => noDataAspects(metrics?.coverage_by_aspect), [metrics]);
  const overview = useMemo(
    () => buildAspectOverview(elements, model, { aspect, parent }, noData),
    [elements, model, aspect, parent, noData],
  );
  const nodes = overview.nodes.filter((n) => n.kind !== "more");
  const statusOf = useMemo(() => new Map(elements.map((e) => [e.id, e.status])), [elements]);
  const missing = useMemo(() => missingParts(elements, model, model.bound), [elements, model]);
  const titleOf = useMemo(() => new Map(elements.map((e) => [e.id, e.title || e.id])), [elements]);
  // Statuses present in the view, each mapped to a slot of the theme's status scale.
  const statusSlots = useMemo(() => {
    const present = [...new Set(nodes.map((n) => statusOf.get(n.id) ?? "none"))].sort();
    return new Map(present.map((st, i) => [st, i % SCALE_SIZE]));
  }, [nodes, statusOf]);
  const legend: { key: string; cls: string }[] =
    colorBy === "coverage"
      ? COVERAGE_KEYS.map((k) => ({ key: k, cls: `health-${k}` }))
      : [...statusSlots].map(([st, i]) => ({ key: st, cls: `tm-slot-${i}` }));

  // @implements REQ-403 — a label wraps at word boundaries; one that still does
  // not fit its cell is hidden rather than cut (the cell's title/aria-label keep it).
  const body = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const el = body.current;
    if (!el) return;
    const fit = () => {
      for (const label of el.querySelectorAll<HTMLElement>(".aspect-treemap-label")) {
        const cell = label.parentElement!.getBoundingClientRect();
        const fits = label.scrollWidth <= label.clientWidth + 1 &&
          label.getBoundingClientRect().bottom <= cell.bottom - 1;
        label.dataset.fits = String(fits);
      }
    };
    fit();
    if (typeof ResizeObserver === "undefined") return;
    const obs = new ResizeObserver(fit);
    obs.observe(el);
    return () => obs.disconnect();
  }, [nodes]);

  return (
    <div className="aspect-treemap" style={{ flexShrink: 0, maxHeight: "30%", overflow: "auto" }} data-spec-id="WID-083" data-testid="aspect-treemap">
      <p data-testid="treemap-count" data-count={overview.total}>
        {overview.total} elements · {parent ? `Descendants of ${parent} (parent excluded).` : aspect ? `Aspect: ${aspect}.` : "All aspects."}
        {" "}{TRACE_SCOPE_DESCRIPTION}
        {overview.hidden > 0 && ` ${overview.hidden} tiles (${overview.hiddenElements} elements) hidden by the 60-tile limit.`}
      </p>
      <nav className="aspect-treemap-breadcrumbs" data-testid="aspect-treemap-breadcrumbs">
        <button className="toolbar-btn" onClick={() => setPath([])}>
          {aspect ?? uiText("treemapAllAspects")}
        </button>
        {path.map((id, i) => (
          <button key={id} className="toolbar-btn" onClick={() => setPath(path.slice(0, i + 1))}>
            {titleOf.get(id) ?? id}
          </button>
        ))}
        <div
          className="aspect-treemap-switch"
          role="group"
          aria-label={uiText("treemapColorBy")}
          data-testid="aspect-treemap-color-by"
        >
          {COLOR_MODES.map((m) => (
            <button
              key={m}
              type="button"
              className={`toolbar-btn${colorBy === m ? " active" : ""}`}
              aria-pressed={colorBy === m}
              onClick={() => setColorBy(m)}
            >
              {uiText(m === "coverage" ? "treemapColorCoverage" : "treemapColorStatus")}
            </button>
          ))}
        </div>
      </nav>
      <div ref={body} className="aspect-treemap-body" style={{ display: "flex", flexWrap: "wrap", minHeight: 240, maxWidth: "100%" }}>
        {nodes.map((n) => {
          const st = statusOf.get(n.id) ?? "none";
          const cls = colorBy === "coverage" ? `health-${n.noData ? "nodata" : n.health}` : `tm-slot-${statusSlots.get(st) ?? 0}`;
          const name = n.kind === "element" ? titleOf.get(n.id) ?? n.label : n.label.replace(/_/g, " ");
          const label = `${name} (${n.size + (n.kind === "element" ? 1 : 0)})`;
          // WID-142: in Coverage mode the tooltip names the missing part; an element with code and a test names none.
          const gap = colorBy === "coverage" && n.kind === "element" ? missing.get(n.id) : undefined;
          return (
            <button
              key={n.id}
              className={`aspect-treemap-cell ${cls}`}
              data-testid="aspect-treemap-cell"
              style={{ flex: `${n.size + 1} 1 ${Math.min(60, 10 + n.size)}px`, minHeight: 40 }}
              title={`${name} (${n.size + (n.kind === "element" ? 1 : 0)} elements${n.kind === "element" ? `: this element and ${n.size} descendants` : ""})${gap ? `. Missing: ${gap === "both" ? "code and test" : gap}` : ""}`}
              data-missing={gap}
              data-element-id={n.kind === "element" ? n.id : undefined}
              aria-label={label}
              onClick={() => n.target && n.kind === "element" && setPath((p) => [...p, n.target as string])}
            >
              <span className="aspect-treemap-label">{label}</span>
            </button>
          );
        })}
      </div>
      <ul className="aspect-treemap-legend" data-testid="aspect-treemap-legend">
        {legend.map((l) => (
          <li key={l.key}>
            <span className={`aspect-treemap-swatch ${l.cls}`} />
            {l.key === "nodata" ? "no data" : l.key}
          </li>
        ))}
      </ul>
    </div>
  );
}
