"use client";

/**
 * @implements WID-109
 * @implements CON-107
 * useResizable — a drag-to-resize handle for a fixed-width side panel
 * (owner decision 2026-09-20 #3: "resizable side panels, like standard
 * UI"). Used by `pages/index.tsx` for both `.panel-left` (the sidebar) and
 * `.panel-right` (Element Detail) — each gets its own hook call with its
 * own `storageKey`/`min`/`max`/`defaultWidth`, so the two panels resize
 * and persist independently.
 *
 * Pure clamp/persist logic (`clampWidth`/`resolveStoredWidth`/
 * `loadStoredWidth`/`saveStoredWidth`) is exported separately from the
 * hook itself so it's unit-testable with plain `vitest run` — no DOM
 * needed for the numbers, only for the pointer-drag wiring — mirroring
 * this codebase's existing SSR-safe `load*`/`save*` pairs (e.g.
 * `components/sidebar/model.ts`'s `loadSidebarTab`/`saveSidebarTab`).
 */
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";

/** Keyboard resize step in px (WID-109 child controls). */
export const KEYBOARD_STEP = 16;

// useLayoutEffect warns during SSR; it only matters in the browser.
const useIsoLayoutEffect = typeof window === "undefined" ? useEffect : useLayoutEffect;

/** Clamp `value` into `[min, max]`; a non-finite `value` (bad localStorage
 * content, a NaN from a broken drag delta, ...) falls back to `min` rather
 * than propagating NaN into a CSS `width`. */
export function clampWidth(value: number, min: number, max: number): number {
  if (!Number.isFinite(value)) return min;
  return Math.min(max, Math.max(min, value));
}

/** Resolve a raw `localStorage` value (or `null`) into a clamped width,
 * falling back to `fallback` (also clamped) when `raw` is absent or not a
 * finite number. */
export function resolveStoredWidth(
  raw: string | null,
  fallback: number,
  min: number,
  max: number,
): number {
  if (raw == null || raw === "") return clampWidth(fallback, min, max);
  const parsed = Number(raw);
  if (!Number.isFinite(parsed)) return clampWidth(fallback, min, max);
  return clampWidth(parsed, min, max);
}

/** SSR-safe read of a persisted panel width; never throws. */
export function loadStoredWidth(key: string, fallback: number, min: number, max: number): number {
  if (typeof window === "undefined") return clampWidth(fallback, min, max);
  try {
    return resolveStoredWidth(window.localStorage.getItem(key), fallback, min, max);
  } catch {
    return clampWidth(fallback, min, max);
  }
}

/** SSR-safe persist of a panel width; silently no-ops if storage is
 * unavailable (private browsing, VSCode webview restrictions). */
export function saveStoredWidth(key: string, width: number): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(key, String(Math.round(width)));
  } catch {
    // no-op
  }
}

export interface UseResizableOptions {
  /** `localStorage` key this panel's width is persisted under. */
  storageKey: string;
  /** Width restored by a double-click on the handle, and used before
   * anything has ever been persisted (or storage is unavailable). */
  defaultWidth: number;
  min: number;
  /** Upper bound in px; a function is re-evaluated on every use so it can
   * track the viewport (e.g. 60% of `window.innerWidth`). */
  max: number | (() => number);
  /** Container whose size affects `max`, for a panel sharing space with a list. */
  boundsElement?: HTMLElement | null;
  /**
   * Which way the panel grows as the pointer moves right:
   *  - `"right"` (default) — the resizer sits on the panel's right edge
   *    (`.panel-left`): dragging right grows it.
   *  - `"left"` — the resizer sits on the panel's left edge
   *    (`.panel-right`): dragging right SHRINKS it (dragging left grows
   *    it).
   */
  grow?: "right" | "left";
}

export interface UseResizableResult {
  /** Current width in px — apply as `style={{ width }}` on the panel. */
  width: number;
  /** True while a drag is in progress (for a resizer highlight class). */
  isDragging: boolean;
  /** Spread onto the drag-handle element (`.panel-resizer`). */
  handleProps: {
    onPointerDown: (e: ReactPointerEvent<HTMLElement>) => void;
    onDoubleClick: () => void;
    onKeyDown: (e: ReactKeyboardEvent<HTMLElement>) => void;
    role: "separator";
    tabIndex: 0;
    "aria-orientation": "vertical";
    "aria-valuemin": number;
    "aria-valuemax": number;
    "aria-valuenow": number;
  };
}

/**
 * Drag-to-resize + double-click-to-reset + persisted width, for one side
 * panel. Pointer events (not mouse events) so touch/pen dragging works
 * too; the move/up listeners are attached to `window` only while
 * `isDragging`, so a fast drag that leaves the handle's own bounds still
 * tracks correctly (the same reason native `resize: horizontal` /
 * split-pane libraries do this).
 */
export function useResizable({
  storageKey,
  defaultWidth,
  min,
  max: maxOpt,
  boundsElement,
  grow = "right",
}: UseResizableOptions): UseResizableResult {
  // A ref keeps `getMax` stable when `max` is an inline function: otherwise
  // the restore effect below re-runs on every render and fights the drag.
  const maxRef = useRef(maxOpt);
  maxRef.current = maxOpt;
  const getMax = useCallback(() => {
    const m = maxRef.current;
    return typeof m === "function" ? m() : m;
  }, []);
  const max = getMax();
  const [width, setWidth] = useState<number>(() => clampWidth(defaultWidth, min, max));
  // Restore the persisted width before first paint (no flash of default).
  useIsoLayoutEffect(() => {
    setWidth(loadStoredWidth(storageKey, defaultWidth, min, getMax()));
  }, [storageKey, defaultWidth, min, getMax]);
  // Re-clamp an already open panel too: a width restored or expanded at
  // 1440 must still leave room for the Inbox list after shrinking to 1100
  // or widening the sidebar.
  useIsoLayoutEffect(() => {
    setWidth((current) => clampWidth(current, min, max));
  }, [min, max]);
  useEffect(() => {
    const updateBounds = () => setWidth((current) => clampWidth(current, min, getMax()));
    window.addEventListener("resize", updateBounds);
    const observer = boundsElement && typeof ResizeObserver !== "undefined"
      ? new ResizeObserver(updateBounds)
      : null;
    if (boundsElement) observer?.observe(boundsElement);
    return () => {
      window.removeEventListener("resize", updateBounds);
      observer?.disconnect();
    };
  }, [boundsElement, min, getMax]);
  const restored = useRef(false);
  const [isDragging, setIsDragging] = useState(false);
  const dragStart = useRef<{ pointerX: number; startWidth: number } | null>(null);

  // Persist on every settled width — including the double-click reset,
  // not just drag-driven changes.
  useEffect(() => {
    // Skip the first run: it holds the pre-restore default and would
    // overwrite the stored value.
    if (!restored.current) {
      restored.current = true;
      return;
    }
    saveStoredWidth(storageKey, width);
  }, [storageKey, width]);

  useEffect(() => {
    if (!isDragging) return;

    function onPointerMove(e: PointerEvent) {
      const start = dragStart.current;
      if (!start) return;
      const dx = e.clientX - start.pointerX;
      const delta = grow === "left" ? -dx : dx;
      setWidth(clampWidth(start.startWidth + delta, min, getMax()));
    }
    function onPointerUp() {
      dragStart.current = null;
      setIsDragging(false);
    }

    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", onPointerUp);
    // A drag that ends outside the window (e.g. the pointer leaves the
    // viewport) still needs to stop — `pointercancel` covers that.
    window.addEventListener("pointercancel", onPointerUp);
    const prevCursor = document.body.style.cursor;
    const prevUserSelect = document.body.style.userSelect;
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    return () => {
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerup", onPointerUp);
      window.removeEventListener("pointercancel", onPointerUp);
      document.body.style.cursor = prevCursor;
      document.body.style.userSelect = prevUserSelect;
    };
  }, [isDragging, grow, min, getMax]);

  const onPointerDown = useCallback(
    (e: ReactPointerEvent<HTMLElement>) => {
      // Only the primary button/touch/pen starts a drag.
      if (e.button !== 0) return;
      e.preventDefault();
      dragStart.current = { pointerX: e.clientX, startWidth: width };
      setIsDragging(true);
    },
    [width],
  );

  const onDoubleClick = useCallback(() => {
    setWidth(clampWidth(defaultWidth, min, getMax()));
  }, [defaultWidth, min, getMax]);

  const onKeyDown = useCallback(
    (e: ReactKeyboardEvent<HTMLElement>) => {
      const sign = grow === "left" ? -1 : 1;
      const hi = getMax();
      let next: number;
      if (e.key === "ArrowLeft") next = width - sign * KEYBOARD_STEP;
      else if (e.key === "ArrowRight") next = width + sign * KEYBOARD_STEP;
      else if (e.key === "Home") next = min;
      else if (e.key === "End") next = hi;
      else return;
      e.preventDefault();
      setWidth(clampWidth(next, min, hi));
    },
    [width, grow, min, getMax],
  );

  return {
    width,
    isDragging,
    handleProps: {
      onPointerDown,
      onDoubleClick,
      onKeyDown,
      role: "separator",
      tabIndex: 0,
      "aria-orientation": "vertical",
      "aria-valuemin": min,
      "aria-valuemax": max,
      "aria-valuenow": Math.round(width),
    },
  };
}
