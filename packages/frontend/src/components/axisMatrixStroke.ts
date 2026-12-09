/**
 * @implements CON-069
 * @implements CON-079
 * AxisMatrix press-drag-release stroke as a pure state machine: a 6 px
 * threshold, preview of the next column with no navigation, one navigation
 * on release over a cell, cancel on release outside a cell or on Escape.
 */
export const STROKE_THRESHOLD_PX = 6;

export interface AxisPath {
  time: string;
  media?: string;
  view?: string;
}

export interface StrokeCell {
  column: 1 | 2 | 3;
  id: string;
}

export interface StrokeDeps {
  current: AxisPath;
  defaultView: (time: string, media: string) => string;
  navigate: (path: Required<AxisPath>) => void;
  preview?: (path: AxisPath | null) => void;
  /** Called once when a gesture enters stroke mode (committed or cancelled). */
  onStroke?: () => void;
}

export function createStroke(deps: StrokeDeps) {
  let start: { x: number; y: number; cell: StrokeCell } | null = null;
  let active = false;
  let previewed: AxisPath | null = null;

  const reset = () => {
    start = null;
    active = false;
    previewed = null;
    deps.preview?.(null);
  };

  /** Path implied by the pressed cell plus the cell under the pointer. */
  const resolve = (from: StrokeCell, to: StrokeCell): AxisPath | null => {
    // CON-079: moving along column 1 or 2 re-targets the current time/media cell
    if (from.column === 1 && to.column === 1) return { time: to.id, media: previewed?.media ?? deps.current.media };
    if (from.column === 2 && to.column === 2) return { time: previewed?.time ?? deps.current.time, media: to.id };
    // @implements CON-079 — the current media/time cell is the last one hovered, not the pressed one
    if (from.column === 2 && to.column === 1) return { time: to.id, media: previewed?.media ?? from.id };
    if (from.column === 1 && to.column === 2) return { time: previewed?.time ?? from.id, media: to.id };
    if (from.column === 1 && to.column === 3 && previewed?.media)
      return { time: previewed?.time ?? from.id, media: previewed.media, view: to.id };
    if (from.column === 2 && to.column === 3)
      return { time: previewed?.time ?? deps.current.time, media: previewed?.media ?? from.id, view: to.id };
    return null;
  };

  return {
    get active() {
      return active;
    },
    down(cell: StrokeCell, x: number, y: number) {
      start = { x, y, cell };
    },
    /** `over` is the cell under the pointer; moving only previews, never navigates. */
    move(x: number, y: number, over: StrokeCell | null) {
      if (!start) return;
      if (!active) {
        if (Math.hypot(x - start.x, y - start.y) <= STROKE_THRESHOLD_PX) return;
        active = true;
        deps.onStroke?.();
      }
      const next = over ? resolve(start.cell, over) : null;
      if (next) {
        previewed = next;
        deps.preview?.(next);
      }
    },
    /** Returns true when the gesture was a stroke (so the click is swallowed). */
    up(cell: StrokeCell | null): boolean {
      if (!start) return false;
      const wasActive = active;
      const from = start.cell;
      const path = cell && wasActive ? resolve(from, cell) : null;
      reset();
      if (!wasActive) return false;
      if (path) {
        const m = path.media as string;
        deps.navigate({ time: path.time, media: m, view: path.view ?? deps.defaultView(path.time, m) });
      } else if (cell && cell.column === 2 && from.column === 2) {
        // released in column 2: keep time, take the pair's default view
        deps.navigate({ time: deps.current.time, media: cell.id, view: deps.defaultView(deps.current.time, cell.id) });
      }
      return true;
    },
    cancel() {
      reset();
    },
    key(e: { key: string }) {
      if (e.key === "Escape") reset();
    },
  };
}
