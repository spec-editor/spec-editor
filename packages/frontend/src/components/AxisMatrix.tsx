"use client";

/**
 * @implements WID-012
 * AxisMatrix — time → media → view in the shell's top-left corner. Replaces
 * the former `AxisSwitcher` axis groups and `CellTabs` of ViewSwitcher.tsx.
 */
import { connectorPath, type Box } from "./axisMatrixConnector";
import { createStroke, STROKE_THRESHOLD_PX, type AxisPath, type StrokeCell } from "./axisMatrixStroke";
import { useEffect, useRef, useState } from "react";
import { logAxisStroke } from "./axisMatrixTelemetry";
import { uiText } from "@/config/uiPresentation";
import { sectionOfView } from "./ViewSwitcher";
import { useOwnerInboxItems } from "@/shell/ownerInboxSelector";
import { MENU_VIEW_CAPACITY, getRegisteredSections, useRegisteredSections as useRegisteredSectionsLive } from "@/shell/registry";
import {
  MEDIA_AXIS_LABEL_KEYS,
  MEDIA_AXIS_TIP_KEYS,
  MEDIA_AXIS_VALUES,
  TIME_AXIS_LABEL_KEYS,
  TIME_AXIS_VALUES,
  axisEligibleViews,
  axisOfView,
  viewForAxes,
  type AxisView,
  type ViewMode,
} from "./ViewSwitcher";

export const VIEW_SLOTS = MENU_VIEW_CAPACITY;
const ACCEL: Record<string, [1 | 2 | 3, number]> = {
  "1": [1, 0], "2": [1, 1], q: [2, 0], w: [2, 1], e: [2, 2], a: [3, 0], s: [3, 1], d: [3, 2],
};

/** Static view catalog slice for a (time, media) pair, in catalog order, no request. */
export function viewSlotsForPair(timeAxis: AxisView["timeAxis"], mediaAxis: AxisView["mediaAxis"]) {
  return axisEligibleViews()
    .filter((v) => v.timeAxis === timeAxis && v.mediaAxis === mediaAxis);
}

export interface AxisMatrixProps {
  value: ViewMode;
  onChange: (mode: ViewMode) => void;
  /** Opens the Owner Inbox (CON-104). */
  onOpenInbox: () => void;
  className?: string;
}

/** @implements WID-012
 * @implements CON-103
 * @implements CON-103.render_inbox_tile
 * @implements CON-114
 * @implements CON-070
 * @implements COM-510
 * @implements CON-071
 * @implements CON-123 @implements CON-130 @implements CON-134 @implements CON-142
 * Three columns: time, media, and the fixed view slots of the current pair
 * (static catalog, no request). Works for an element of any type.
 * Keys: arrows within a column, Tab between columns (roving tabindex),
 * Enter selects, 1/2 · q/w/e · a/s/d accelerators.
 * Only axis values with at least one currently-registered view are visible;
 * hidden placeholders retain their row and the width of every axis label. */
export function AxisMatrix({ value, onChange, onOpenInbox, className }: AxisMatrixProps) {
  useRegisteredSectionsLive();
  // CON-114: the Inbox is a selection of its own: only the tile and TEXT are active, column 3 is empty.
  const inboxOpen = sectionOfView(value) === "inbox";
  // @implements REQ-417 — the badge follows the event stream only while the inbox is shown.
  const { activeCount } = useOwnerInboxItems(inboxOpen);
  const views = axisEligibleViews();
  const current = inboxOpen
    ? { timeAxis: undefined, mediaAxis: "text" as AxisView["mediaAxis"] }
    : axisOfView(views, value);
  const [expanded, setExpanded] = useState(false);
  const [held, setHeld] = useState(false);
  // CON-069: availability follows the stroke's preview without committing it.
  const [preview, setPreview] = useState<AxisPath | null>(null);
  const selectedTime = preview?.time ?? current.timeAxis ?? "design";
  const availableTimeAxes = TIME_AXIS_VALUES.filter((t) => views.some((v) => v.timeAxis === t));
  // CON-134: media cells with no view for the current selection are hidden;
  // the Inbox selection has TEXT only. Their placeholders keep the geometry.
  const availableMediaAxes = MEDIA_AXIS_VALUES.filter((m) =>
    inboxOpen && !preview ? m === "text" : views.some((v) => v.timeAxis === selectedTime && v.mediaAxis === m),
  );
  const onlyMedia = availableMediaAxes.length === 1 ? availableMediaAxes[0] : undefined;
  const selectedMedia = onlyMedia ?? preview?.media ?? current.mediaAxis;

  // @implements CON-134 @implements CON-069 — preview only pairs with views.
  const previewPath = (path: AxisPath | null) => {
    if (!path) return setPreview(null);
    const target = views.find((v) => v.timeAxis === path.time && v.mediaAxis === path.media)
      ?? views.find((v) => v.timeAxis === path.time);
    setPreview(target ? { ...path, media: target.mediaAxis } : null);
  };
  const downAt = useRef<{ x: number; y: number } | null>(null);
  const strokeRef = useRef<ReturnType<typeof createStroke> | null>(null);
  const cellAt = (x: number, y: number): StrokeCell | null => {
    const el = (document.elementFromPoint(x, y) as HTMLElement | null)?.closest<HTMLElement>("[data-axis-column]");
    return el ? { column: Number(el.dataset.axisColumn) as 1 | 2 | 3, id: el.dataset.axisId as string } : null;
  };
  // The cell at (x, y) only when the pointer is at least `inset` px inside it on every side.
  const cellWellInside = (x: number, y: number, inset: number): StrokeCell | null => {
    const hit = cellAt(x, y);
    const same = (dx: number, dy: number) => {
      const c = cellAt(x + dx, y + dy);
      return c?.column === hit?.column && c?.id === hit?.id;
    };
    return hit && same(-inset, -inset) && same(inset, -inset) && same(-inset, inset) && same(inset, inset) ? hit : null;
  };
  const pressedCell = useRef<StrokeCell | null>(null);
  const arrowCell = useRef<StrokeCell | null>(null);
  const moved = useRef(false);
  const startedAt = useRef(0);
  const pathRef = useRef("");
  pathRef.current = `${current.timeAxis}/${current.mediaAxis}/${value}`;
  useEffect(() => {
    if (!held) return;
    const move = (e: PointerEvent) => {
      const from = pressedCell.current;
      const hit = cellAt(e.clientX, e.clientY);
      // @implements WID-012 @implements CON-069 — a stroke heading diagonally to the next column
      // clips the corner of a neighbour cell of the pressed column; only a pointer well inside
      // such a cell re-targets the stroke (CON-079), so the pressed cell stays the path's start.
      const over =
        hit && from && hit.column === from.column && hit.id !== arrowCell.current?.id
          ? cellWellInside(e.clientX, e.clientY, STROKE_THRESHOLD_PX)
          : hit;
      strokeRef.current?.move(e.clientX, e.clientY, over);
      // CON-077: the cell under the held pointer, in any column, becomes the stroke's current cell
      if (over && from && (over.column !== arrowCell.current?.column || over.id !== arrowCell.current?.id)) {
        arrowCell.current = over;
        if (over.column < 3) chosen.current[over.column] = over.id;
        showPressArrows(over);
      }
    };
    // @implements CON-123 — a release over a cell keeps only the path arrows until the next gesture
    // starts (the ended-gesture mode of showPressArrows drops the next-column hints);
    // release outside any cell, pointercancel and Escape remove all arrows.
    const end = (cancelled: boolean, keepArrows = false) => {
      setHeld(false);
      if (!cancelled && keepArrows && arrowCell.current) showPressArrows(arrowCell.current, true);
      else setPressArrows(null);
      if (moved.current) {
        logAxisStroke(pathRef.current, Date.now() - startedAt.current, cancelled);
      }
      downAt.current = null;
      moved.current = false;
    };
    const up = (e: PointerEvent) => {
      const over = cellAt(e.clientX, e.clientY);
      strokeRef.current?.up(over);
      end(false, !!over);
    };
    const cancel = () => {
      strokeRef.current?.cancel();
      end(true);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", cancel);
    const esc = (e: KeyboardEvent) => {
      if (e.key === "Escape") cancel();
    };
    window.addEventListener("keydown", esc);
    return () => {
      window.removeEventListener("keydown", esc);
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", cancel);
    };
  }, [held]);
  // @implements CON-077 @implements CON-079 @implements CON-100 — press-time arrows from the held cell to the reachable
  // cells of the next column, on the CON-078 centre-to-centre geometry.
  const [pressArrows, setPressArrows] = useState<{ w: number; h: number; lines: string[] } | null>(null);
  // CON-123: the stroke's chosen cell per column passed, for the path arrows.
  const chosen = useRef<Partial<Record<1 | 2 | 3, string>>>({});
  // `ended`: the gesture is over, so only the path arrows stay and the next-column hints are dropped (CON-123).
  const showPressArrows = (cell: StrokeCell, ended = false) => {
    const root = rootRef.current;
    if (!root) return setPressArrows(null);
    const box = root.getBoundingClientRect();
    const from = root.querySelector<HTMLElement>(`[data-axis-column="${cell.column}"][data-axis-id="${cell.id}"]`);
    if (!from) return setPressArrows(null);
    const rel = (el: HTMLElement): Box => {
      const r = el.getBoundingClientRect();
      return { left: r.left - box.left, right: r.right - box.left, top: r.top - box.top, bottom: r.bottom - box.top };
    };
    const a = rel(from);
    const cells = Array.from(root.querySelectorAll<HTMLElement>("[data-axis-column]"));
    const targets = cells.filter((el) => el.dataset.axisColumn === String(cell.column + 1) && !(el as HTMLButtonElement).disabled);
    const lines = ended || cell.column === 3 ? [] : targets.map((to) => connectorPath(a, rel(to)));
    // CON-123: one arrow between the chosen cells of each pair of consecutive columns, up to the pointer's cell
    const pathCells = ([1, 2, 3] as const)
      .filter((c) => c <= cell.column)
      .map((c) => (c === cell.column ? cell.id : chosen.current[c]))
      .map((id, i) => (id ? root.querySelector<HTMLElement>(`[data-axis-column="${i + 1}"][data-axis-id="${id}"]`) : null))
      .filter((el): el is HTMLElement => !!el);
    pathCells.slice(1).forEach((el, i) => lines.push(connectorPath(rel(pathCells[i]), rel(el))));
    setPressArrows(lines.length ? { w: box.width, h: box.height, lines } : null);
  };
  // CON-079: once column 3 is rebuilt for the hovered pair, redraw from the new DOM
  useEffect(() => {
    if (held && arrowCell.current) showPressArrows(arrowCell.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [preview]);
  const onPointerDown = (e: React.PointerEvent) => {
    const hit = cellAt(e.clientX, e.clientY);
    // The Inbox's sole TEXT choice keeps the Inbox selected.
    const cell = inboxOpen && hit?.column === 2 ? null : hit;
    // CON-123: every gesture starts from an empty arrow layer
    setPressArrows(null);
    chosen.current = cell && cell.column < 3 ? { [cell.column]: cell.id } : {};
    pressedCell.current = cell;
    arrowCell.current = cell;
    if (cell) showPressArrows(cell);
    strokeRef.current = cell
      ? createStroke({
          current: { time: current.timeAxis ?? "", media: current.mediaAxis, view: value },
          defaultView: (t, m) => viewForAxes(views, t as AxisView["timeAxis"], m as AxisView["mediaAxis"], "time") ?? value,
          navigate: (p) => onChange(p.view),
          preview: previewPath,
          onStroke: () => {
            moved.current = true;
          },
        })
      : null;
    if (cell) strokeRef.current?.down(cell, e.clientX, e.clientY);
    if (cell?.column === 1) previewPath({ time: cell.id, media: current.mediaAxis });
    // @implements CON-079 — a press on a media cell rebuilds column 3 at once, with the press-time arrows.
    if (cell?.column === 2) previewPath({ time: current.timeAxis ?? selectedTime, media: cell.id });
    downAt.current = { x: e.clientX, y: e.clientY };
    moved.current = false;
    startedAt.current = Date.now();
    setHeld(true);
  };

  const slots = inboxOpen && !preview
    ? []
    : viewSlotsForPair(
        selectedTime as AxisView["timeAxis"],
        selectedMedia as AxisView["mediaAxis"],
      );
  // Reserve every row any registered pair can need, including while Inbox is open.
  const viewSlotCount = Math.max(VIEW_SLOTS, ...TIME_AXIS_VALUES.flatMap((time) =>
    MEDIA_AXIS_VALUES.map((media) => views.filter((v) => v.timeAxis === time && v.mediaAxis === media).length),
  ));
  const autoSelectedView = !inboxOpen && !preview
    && (current.mediaAxis !== selectedMedia || (slots.length === 1 && slots[0].id !== value))
    ? slots[0]?.id
    : undefined;
  useEffect(() => {
    // @implements CON-134 — commit a sole choice, never a stroke preview.
    if (autoSelectedView) onChange(autoSelectedView);
  }, [autoSelectedView, onChange]);
  const rootRef = useRef<HTMLDivElement>(null);
  // @implements WID-012 — connector through the centres of the selected cells
  // (time -> media -> view), CON-078 geometry: straight, diagonal across rows.
  const [connector, setConnector] = useState<{ w: number; h: number; d: string } | null>(null);
  useEffect(() => {
    const root = rootRef.current;
    if (!root) return;
    const box = root.getBoundingClientRect();
    const rel = (el: HTMLElement): Box => {
      const r = el.getBoundingClientRect();
      return { left: r.left - box.left, right: r.right - box.left, top: r.top - box.top, bottom: r.bottom - box.top };
    };
    const picked = ["1", "2", "3"].flatMap((col) => {
      const el = root.querySelector<HTMLElement>(`[data-axis-cell="${col}"][aria-selected="true"]`);
      return el ? [el] : [];
    });
    if (picked.length < 2) return setConnector(null);
    const d = picked
      .slice(1)
      .map((el, i) => connectorPath(rel(picked[i]), rel(el)))
      .join(" ");
    setConnector({ w: box.width, h: box.height, d });
  }, [value, preview, expanded, views.length]);
  const cellsOf = (col: number) =>
    Array.from(rootRef.current?.querySelectorAll<HTMLButtonElement>(`[data-axis-cell="${col}"]:not(:disabled)`) ?? []);
  const onKeyDown = (e: React.KeyboardEvent) => {
    // @implements WID-012 — Tab moves through the three matrix columns. Within
    // the destination column, focus the selected cell (or its first available
    // slot); this leaves ordinary page Tab navigation intact outside matrix cells.
    if (e.key === "Tab" && (e.target as HTMLElement).dataset.axisCell) {
      const from = Number((e.target as HTMLElement).dataset.axisCell);
      const next = from + (e.shiftKey ? -1 : 1);
      if (next >= 1 && next <= 3) {
        const cells = cellsOf(next);
        if (cells.length) {
          e.preventDefault();
          const selected = cells.find((cell) => cell.getAttribute("aria-selected") === "true");
          (selected ?? cells[0]).focus();
        }
      }
      return;
    }
    const acc = ACCEL[e.key.toLowerCase()];
    if (acc && !e.ctrlKey && !e.metaKey && !e.altKey) {
      const all = Array.from(rootRef.current?.querySelectorAll<HTMLButtonElement>(`[data-axis-cell="${acc[0]}"]:not([data-axis-inbox])`) ?? []);
      const cell = all[acc[1]];
      if (cell && !cell.disabled) {
        e.preventDefault();
        cell.click();
        cell.focus();
      }
      return;
    }
    // @implements WID-012 — Enter selects the focused cell; Space too on the Inbox tile (CON-104)
    if (e.key === "Enter" || (e.key === " " && (e.target as HTMLElement).dataset?.axisInbox)) {
      const target = e.target as HTMLButtonElement;
      if (!target.dataset?.axisCell || target.disabled) return;
      e.preventDefault();
      target.click();
      return;
    }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    const col = Number((e.target as HTMLElement).dataset.axisCell);
    if (!col) return;
    const cells = cellsOf(col);
    const i = cells.indexOf(e.target as HTMLButtonElement);
    const step = e.key === "ArrowDown" || e.key === "ArrowRight" ? 1 : -1;
    if (i < 0 || !cells.length) return;
    e.preventDefault();
    cells[(i + step + cells.length) % cells.length].focus();
  };

  const selectTime = (timeAxis: AxisView["timeAxis"]) => {
    const target = viewForAxes(views, timeAxis, current.mediaAxis, "time");
    if (target) onChange(target);
  };
  const selectMedia = (mediaAxis: AxisView["mediaAxis"]) => {
    if (inboxOpen) return;
    const target = viewForAxes(views, current.timeAxis ?? "design", mediaAxis, "media");
    if (target) onChange(target);
  };

  return (
    <div
      ref={rootRef}
      onKeyDown={onKeyDown}
      className={`axis-switcher ${expanded ? "expanded" : ""} ${className || ""}`}
      data-testid="axis-switcher"
      data-spec-id="WID-012"
      onPointerDown={onPointerDown}
      style={{ touchAction: "none" }}
    >
      <button
        type="button"
        className="axis-switcher-path"
        aria-expanded={expanded}
        aria-label={uiText("axisPathLabel")}
        data-tip={uiText("axisPathTip")}
        data-testid="axis-path"
        onClick={() => setExpanded((x) => !x)}
      >
        <span className="axis-chip">{current.timeAxis ? uiText(TIME_AXIS_LABEL_KEYS[current.timeAxis]) : "—"}</span>
        <span className="axis-chip">{uiText(MEDIA_AXIS_LABEL_KEYS[current.mediaAxis])}</span>
        <span className="axis-chip">{getRegisteredSections().flatMap((s) => s.views).find((v) => v.id === value)?.label ?? value}</span>
      </button>
      <div className="axis-switcher-group" data-spec-id="CON-075">
        {/* Keep the Inbox wrapper in the tile layout too: an inline button's
            baseline would otherwise add space below the first row. */}
        <div className="axis-switcher-group axis-switcher-inbox" role="tablist" aria-label={uiText("axisInboxLabel")} data-spec-id="CON-130">
        {/* @implements CON-103 @implements CON-103.render_inbox_tile @implements CON-134 — sizer reserves the count slot in row 1 so column geometry stays stable when the badge is absent and the Inbox label stays centered. */}
        <span className="section-tab axis-cell-sizer" aria-hidden="true">
          {uiText("axisInboxLabel")}
          <span className="axis-inbox-count">00</span>
        </span>
        {/* @implements CON-103 @implements CON-103.render_inbox_tile @implements CON-104 @implements CON-105 @implements CON-114 — Inbox tile on top of column 1:
            in the roving tabindex (data-axis-cell) but not a time-axis cell (no data-axis-column,
            so no press arrows and no stroke), count = owner open questions, hidden at zero. */}
        <button
          type="button"
          role="tab"
          className={`section-tab axis-inbox-tile${inboxOpen ? " active" : ""}`}
          aria-selected={inboxOpen}
          onClick={onOpenInbox}
          tabIndex={inboxOpen ? 0 : -1}
          data-axis-cell="1"
          data-axis-inbox="true"
          data-spec-id="CON-103"
          data-tip={uiText("axisInboxTip")}
          data-testid="axis-inbox-tile"
        >
          {uiText("axisInboxLabel")}
          {activeCount !== undefined && activeCount > 0 && (
            <span className="axis-inbox-count" data-testid="axis-inbox-count" data-spec-id="WID-048">{activeCount}</span>
          )}
        </button>
        </div>
        <div className="axis-switcher-group" role="tablist" aria-label={uiText("axisTimeLabel")} data-testid="axis-switcher-time" data-spec-id="CON-130">
        {TIME_AXIS_VALUES.map((t) => !availableTimeAxes.includes(t) ? (
          <span key={t} className="section-tab axis-cell-hidden" aria-hidden="true" data-axis-hidden={t}>
            {uiText(TIME_AXIS_LABEL_KEYS[t])}
          </span>
        ) : (
          <button
            key={t}
            type="button"
            role="tab"
            aria-selected={!inboxOpen && current.timeAxis === t}
            className={`section-tab ${current.timeAxis === t ? "active" : ""} ${held && arrowCell.current?.column === 1 && arrowCell.current.id === t ? "pressed" : ""}`}
            onClick={() => selectTime(t)}
            tabIndex={!inboxOpen && current.timeAxis === t ? 0 : -1}
            data-axis-cell="1"
            data-axis-column="1"
            data-axis-id={t}
            data-tip={uiText("axisTimeTip")}
            data-testid={`axis-time-${t}`}
          >
            {uiText(TIME_AXIS_LABEL_KEYS[t])}
          </button>
        ))}
        </div>
      </div>
      {/* @implements CON-076 @implements CON-134 — only reachable media cells are controls;
          inert placeholders preserve sizing without entering keyboard navigation or stroke hit testing. */}
      <div className="axis-switcher-group" role="tablist" aria-label={uiText("axisMediaLabel")} data-tip={uiText("axisMediaTip")} data-testid="axis-switcher-media" data-spec-id="CON-130">
        {MEDIA_AXIS_VALUES.map((m) => !availableMediaAxes.includes(m) ? (
          <span key={m} className="section-tab axis-cell-hidden" aria-hidden="true" data-axis-hidden={m}>
            {uiText(MEDIA_AXIS_LABEL_KEYS[m])}
          </span>
        ) : (
          <button
            key={m}
            type="button"
            role="tab"
            aria-selected={selectedMedia === m}
            className={`section-tab ${selectedMedia === m ? "active" : ""} ${held && arrowCell.current?.column === 2 && arrowCell.current.id === m ? "pressed" : ""}`}
            onClick={() => selectMedia(m)}
            tabIndex={selectedMedia === m ? 0 : -1}
            data-axis-cell="2"
            data-axis-column="2"
            data-axis-id={m}
            data-tip={uiText(MEDIA_AXIS_TIP_KEYS[m])}
            data-testid={`axis-media-${m}`}
          >
            {uiText(MEDIA_AXIS_LABEL_KEYS[m])}
          </button>
        ))}
      </div>
      <div className="axis-switcher-group axis-switcher-view" role="tablist" aria-label={uiText("axisViewLabel")} data-testid="axis-switcher-view" data-spec-id="CON-130">
        {/* CON-071: sizers share the first grid cell, reserving every registered label without adding rows. */}
        {Array.from(new Set(views.map((v) => v.label))).map((label) => (
          <span key={`size-${label}`} className="section-tab axis-cell-sizer" aria-hidden="true">{label}</span>
        ))}
        {Array.from({ length: viewSlotCount }, (_, i) => {
          const v = slots[i];
          // CON-071: an empty slot draws no tile; it keeps its grid row.
          if (!v) {
            return (
              <span key={`empty-${i}`} className="section-tab axis-cell-hidden" aria-hidden="true"
                style={{ gridColumn: 1, gridRow: i + 1 }} data-axis-hidden={`slot-${i}`} />
            );
          }
          return (
            <button
              key={v.id}
              type="button"
              role="tab"
              aria-selected={v.id === value}
              tabIndex={v.id === value ? 0 : -1}
              className={`section-tab ${v.id === value ? "active" : ""} ${held && preview ? "hint" : ""} ${held && arrowCell.current?.column === 3 && arrowCell.current.id === v.id ? "pressed" : ""}`}
              style={{ gridColumn: 1, gridRow: i + 1 }}
              onClick={() => onChange(v.id)}
              data-axis-cell="3"
              data-axis-column="3"
              data-axis-id={v.id}
              data-tip={v.label}
              data-testid={`axis-view-${v.id}`}
            >
              {v.label}
            </button>
          );
        })}
      </div>
      {/* @implements CON-142 — the current selection's connector is hidden while a gesture is held */}
      {connector && !held && (
        <svg
          className="axis-switcher-connector"
          data-testid="axis-connector"
          aria-hidden="true"
          width={connector.w}
          height={connector.h}
          style={{ position: "absolute", left: 0, top: 0, pointerEvents: "none" }}
        >
          <path d={connector.d} fill="none" stroke="var(--accent)" strokeWidth={2} />
        </svg>
      )}
      {pressArrows && (
        <svg
          className="axis-switcher-connector"
          data-testid="axis-press-arrows"
          aria-hidden="true"
          width={pressArrows.w}
          height={pressArrows.h}
          style={{ position: "absolute", left: 0, top: 0, pointerEvents: "none" }}
        >
          <defs>
            <marker id="axis-press-head" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto" markerUnits="userSpaceOnUse">
              <path d="M0 0 L8 4 L0 8 Z" fill="var(--accent)" />
            </marker>
          </defs>
          {pressArrows.lines.map((d, i) => (
            <path key={i} d={d} fill="none" stroke="var(--accent)" strokeWidth={2} markerEnd="url(#axis-press-head)" />
          ))}
        </svg>
      )}
    </div>
  );
}
