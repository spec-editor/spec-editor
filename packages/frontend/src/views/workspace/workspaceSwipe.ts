"use client";

/**
 * @implements SCR-020
 *
 * Horizontal swipe-to-switch-tab for the Workspace panels area
 * (SRC-BUG-064): a `touchstart`/`touchend` gesture recognizer scoped to the
 * panels container, kept in its own module so the pure direction math
 * (`swipeDirection`) is unit-testable without a DOM — the same split
 * `views/timeline/viewportInteractions.ts` vs
 * `useTimelineLanesInteraction.ts` uses for pointer gestures.
 *
 * A vertical drag (scrolling the file tree or the agents log) is
 * deliberately not treated as a tab switch: the gesture only commits once
 * horizontal travel clears both an absolute pixel threshold and a 2:1 ratio
 * over vertical travel. Listeners are `{ passive: true }` (no
 * `preventDefault`), so vertical scrolling inside a panel is never
 * intercepted — only `touchend` decides anything, after the scroll already
 * happened natively.
 */
import { useEffect, useRef } from "react";
import type { RefObject } from "react";

const SWIPE_THRESHOLD_PX = 50;
const HORIZONTAL_TO_VERTICAL_RATIO = 2;

/**
 * `null` when the gesture isn't a horizontal swipe (too short, or more
 * vertical than horizontal travel); otherwise `1` for a leftward swipe
 * (next tab) or `-1` for a rightward swipe (previous tab).
 */
export function swipeDirection(deltaX: number, deltaY: number): 1 | -1 | null {
  if (Math.abs(deltaX) < SWIPE_THRESHOLD_PX) return null;
  if (Math.abs(deltaX) < Math.abs(deltaY) * HORIZONTAL_TO_VERTICAL_RATIO) return null;
  return deltaX < 0 ? 1 : -1;
}

/** Attaches touch listeners to `ref`'s element and calls `onSwipe` with the
 * tab-index delta (`1`/`-1`) once a horizontal swipe commits on release. */
export function useWorkspaceSwipe(ref: RefObject<HTMLElement | null>, onSwipe: (direction: 1 | -1) => void): void {
  const startRef = useRef<{ x: number; y: number } | null>(null);
  const onSwipeRef = useRef(onSwipe);
  onSwipeRef.current = onSwipe;

  useEffect(() => {
    const el = ref.current;
    if (!el) return;

    function onTouchStart(e: TouchEvent) {
      const touch = e.touches[0];
      startRef.current = touch ? { x: touch.clientX, y: touch.clientY } : null;
    }

    function onTouchEnd(e: TouchEvent) {
      const start = startRef.current;
      startRef.current = null;
      const touch = e.changedTouches[0];
      if (!start || !touch) return;
      const direction = swipeDirection(touch.clientX - start.x, touch.clientY - start.y);
      if (direction) onSwipeRef.current(direction);
    }

    el.addEventListener("touchstart", onTouchStart, { passive: true });
    el.addEventListener("touchend", onTouchEnd, { passive: true });
    return () => {
      el.removeEventListener("touchstart", onTouchStart);
      el.removeEventListener("touchend", onTouchEnd);
    };
  }, [ref]);
}
