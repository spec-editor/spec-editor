"use client";

/**
 * @implements WID-040
 *
 * Pointer-interaction wiring for the Timeline's lanes area — the DOM half
 * of WID-040, paired with the pure zoom/pan/brush/fit math in
 * viewportInteractions.ts (kept separate so that math is unit-testable
 * without a browser, mirroring `layout/useResizable.ts`'s split):
 *
 *  - wheel: scroll the lanes vertically; Ctrl/Cmd + wheel zooms anchored at
 *    the cursor's time position.
 *  - drag: pan the lanes area.
 *  - Shift-drag (or `brushMode: true`, for a toolbar toggle): brush-select
 *    an arbitrary range, committed to the viewport (and `onBrushSelect`) on
 *    release. This is the disambiguation between pan and brush the widget
 *    requires — a plain drag always pans, so panning stays a single click
 *    away with no modifier to remember.
 *  - double-click: fit the whole `[fullStart, fullEnd]` range.
 *
 * Controlled: the caller owns `domainStart`/`domainEnd` and gets updates
 * through `onViewportChange`; this hook holds no viewport state itself,
 * only the transient in-progress drag gesture.
 *
 * Wheel needs a real (non-passive) native listener: React registers its
 * synthetic `onWheel` prop passively by default, so calling
 * `preventDefault()` from a JSX handler is silently ignored and the page
 * would scroll underneath the zoom. This hook attaches the listener
 * directly to the lanes container (not `window`/`document`), scoped to
 * `{ passive: false }`, so it only captures wheel input while the pointer
 * is actually over this widget — deliberately, the same trade-off a map or
 * video scrubber makes — and never touches scrolling anywhere else on the
 * page. Pan/brush likewise only ever start from a `pointerdown` inside the
 * container; the move/up listeners then live on `window` (so a fast drag
 * that leaves the container's bounds still tracks), exactly as
 * `layout/useResizable.ts` does, and nothing here listens for `touchmove`,
 * so touch scrolling elsewhere on the page is never intercepted.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent, RefObject } from "react";
import { createScaleMapping, type ScaleMapping } from "./scaleMapping";
import {
  brushRangeFromPixels,
  fitDomain,
  panByPixels,
  zoomAtPixel,
  type Domain,
  type TimeRange,
} from "./viewportInteractions";

/** Wheel-notch zoom step: ~15% per notch, matching the common feel of
 * map/graph zoom controls (small enough that fast scrolling doesn't
 * overshoot, large enough that a single notch is perceptible). */
const ZOOM_IN_FACTOR = 0.85;
const ZOOM_OUT_FACTOR = 1 / ZOOM_IN_FACTOR;

/** Below this pixel travel, a Shift/brush-mode drag is treated as a click
 * (e.g. a mis-timed Shift+click) rather than committing an empty brush. */
const BRUSH_CLICK_THRESHOLD_PX = 3;

export interface UseTimelineLanesInteractionOptions {
  domainStart: number;
  domainEnd: number;
  fullStart: number;
  fullEnd: number;
  /** Pixel width of the lanes area — must match the `ScaleMapping` the caller renders with. */
  width: number;
  onViewportChange: (domain: Domain) => void;
  onBrushSelect?: (range: TimeRange) => void;
  minSpanMs?: number;
  /** Forces every drag to be a brush regardless of Shift — for a toolbar
   * "brush mode" toggle button. The dedicated-mode half of the pan/brush
   * disambiguation; Shift-drag works whether or not this is set. */
  brushMode?: boolean;
}

export interface UseTimelineLanesInteractionResult {
  containerRef: RefObject<HTMLDivElement | null>;
  /** Current `ScaleMapping` for `[domainStart, domainEnd]` over `width` — render lanes/axis through this. */
  scale: ScaleMapping;
  /** Live brush rectangle in container-local pixels while a brush drag is in progress, else `null`. */
  brushPx: { start: number; end: number } | null;
  isPanning: boolean;
  onPointerDown: (e: ReactPointerEvent<HTMLDivElement>) => void;
  onDoubleClick: () => void;
}

type Gesture =
  | { kind: "pan"; startClientX: number; startDomain: Domain }
  | { kind: "brush"; startPx: number; currentPx: number };

export function useTimelineLanesInteraction({
  domainStart,
  domainEnd,
  fullStart,
  fullEnd,
  width,
  onViewportChange,
  onBrushSelect,
  minSpanMs,
  brushMode,
}: UseTimelineLanesInteractionOptions): UseTimelineLanesInteractionResult {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const gestureRef = useRef<Gesture | null>(null);
  const [brushPx, setBrushPx] = useState<{ start: number; end: number } | null>(null);
  const [dragKind, setDragKind] = useState<"pan" | "brush" | null>(null);

  const scale = createScaleMapping(domainStart, domainEnd, width);

  const pixelFromClientX = useCallback((clientX: number): number => {
    const rect = containerRef.current?.getBoundingClientRect();
    return rect ? clientX - rect.left : 0;
  }, []);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const lanesEl = el;
    function onWheel(e: WheelEvent) {
      e.preventDefault();
      // Plain wheel scrolls the lanes vertically and never touches the time
      // scale; only Ctrl/Cmd + wheel zooms (the preset buttons are the other
      // zoom path).
      if (!e.ctrlKey && !e.metaKey) {
        lanesEl.scrollTop += e.deltaY;
        return;
      }
      const currentScale = createScaleMapping(domainStart, domainEnd, width);
      const pivotPx = pixelFromClientX(e.clientX);
      const factor = e.deltaY < 0 ? ZOOM_IN_FACTOR : ZOOM_OUT_FACTOR;
      onViewportChange(zoomAtPixel(currentScale, pivotPx, factor, { minSpanMs }));
    }
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [domainStart, domainEnd, width, pixelFromClientX, onViewportChange, minSpanMs]);

  const onPointerDown = useCallback(
    (e: ReactPointerEvent<HTMLDivElement>) => {
      if (e.button !== 0) return;
      const px = pixelFromClientX(e.clientX);
      if (brushMode || e.shiftKey) {
        gestureRef.current = { kind: "brush", startPx: px, currentPx: px };
        setBrushPx({ start: px, end: px });
        setDragKind("brush");
      } else {
        gestureRef.current = { kind: "pan", startClientX: e.clientX, startDomain: { domainStart, domainEnd } };
        setDragKind("pan");
      }
    },
    [pixelFromClientX, brushMode, domainStart, domainEnd],
  );

  useEffect(() => {
    if (!dragKind) return;

    function onPointerMove(e: PointerEvent) {
      const gesture = gestureRef.current;
      if (!gesture) return;
      if (gesture.kind === "pan") {
        const deltaPx = e.clientX - gesture.startClientX;
        const panScale = createScaleMapping(gesture.startDomain.domainStart, gesture.startDomain.domainEnd, width);
        onViewportChange(panByPixels(panScale, deltaPx));
      } else {
        const px = pixelFromClientX(e.clientX);
        gestureRef.current = { ...gesture, currentPx: px };
        setBrushPx({ start: Math.min(gesture.startPx, px), end: Math.max(gesture.startPx, px) });
      }
    }

    function commitBrush(gesture: Extract<Gesture, { kind: "brush" }>) {
      setBrushPx(null);
      if (Math.abs(gesture.currentPx - gesture.startPx) < BRUSH_CLICK_THRESHOLD_PX) return;
      const liveScale = createScaleMapping(domainStart, domainEnd, width);
      const range = brushRangeFromPixels(liveScale, gesture.startPx, gesture.currentPx);
      onBrushSelect?.(range);
      onViewportChange({ domainStart: range.start, domainEnd: range.end });
    }

    function onPointerUp() {
      const gesture = gestureRef.current;
      gestureRef.current = null;
      setDragKind(null);
      if (gesture?.kind === "brush") commitBrush(gesture);
    }

    function onPointerCancel() {
      gestureRef.current = null;
      setDragKind(null);
      setBrushPx(null);
    }

    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", onPointerUp);
    window.addEventListener("pointercancel", onPointerCancel);
    return () => {
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerup", onPointerUp);
      window.removeEventListener("pointercancel", onPointerCancel);
    };
  }, [dragKind, width, domainStart, domainEnd, pixelFromClientX, onViewportChange, onBrushSelect]);

  const onDoubleClick = useCallback(() => {
    onViewportChange(fitDomain(fullStart, fullEnd, minSpanMs));
  }, [fullStart, fullEnd, minSpanMs, onViewportChange]);

  return { containerRef, scale, brushPx, isPanning: dragKind === "pan", onPointerDown, onDoubleClick };
}
