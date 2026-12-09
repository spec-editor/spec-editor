"use client";

/**
 * @implements WID-041
 *
 * Hover/pin state machine behind the Timeline's element-details widget:
 * replaces the browser's native `title` (which can't show structured
 * who/what/duration/outcome/cost fields, only one plain string) with a
 * custom card, plus a click-to-pin panel that stays open until closed.
 *
 *  - Show/hide run on independent delays (`showDelayMs`/`hideDelayMs`) so a
 *    quick pass over a marker doesn't flash a card, and so it doesn't
 *    vanish the instant the cursor slips off it.
 *  - Moving between two adjacent markers must not flicker: `onPointerLeave`
 *    only *schedules* a hide, and the next marker's `onPointerEnter` cancels
 *    that pending hide and swaps the shown target immediately (skipping
 *    `showDelayMs`) whenever something is already visible — the same
 *    "grace window" a menu/submenu hand-off uses.
 *  - A pan/zoom (tracked here via `domainStart`/`domainEnd`, the same pair
 *    `useTimelineLanesInteraction` drives) invalidates whatever the cursor
 *    was over, so the hover card is dropped rather than left stale over
 *    content that just moved out from under it.
 *  - Pin state is independent of hover: it only ever changes on click or
 *    `closePinned()`, so the panel is safe to leave open while the mouse
 *    wanders elsewhere.
 *  - Clicking the already-pinned element again closes the panel (a toggle,
 *    not just an "open"), Escape closes it from anywhere, and the marker
 *    that opened it regains focus on close so keyboard users don't lose
 *    their place on the timeline. `aria-pressed` on the returned marker
 *    props lets the caller highlight whichever element is currently pinned.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import type { TimelineElementDetails } from "./timelineDetails";

export const HOVER_SHOW_DELAY_MS = 200;
export const HOVER_HIDE_DELAY_MS = 150;

export interface TimelineHoverState {
  details: TimelineElementDetails;
  x: number;
  y: number;
}

export interface UseTimelineElementDetailsOptions {
  /** Current viewport domain; a change (pan/zoom) hides any open hover card. */
  domainStart: number;
  domainEnd: number;
  showDelayMs?: number;
  hideDelayMs?: number;
}

interface PointerLike {
  clientX: number;
  clientY: number;
}

interface ActivationLike {
  currentTarget: EventTarget | null;
}

interface KeyActivationLike extends ActivationLike {
  key: string;
  preventDefault: () => void;
}

export interface MarkerDetailHandlers {
  onPointerEnter: (e: PointerLike) => void;
  onPointerMove: (e: PointerLike) => void;
  onPointerLeave: () => void;
  onClick: (e?: ActivationLike) => void;
  /** Enter/Space activates the marker like a click — the timeline's markers
   * are keyboard-focusable (see `tabIndex`/`role` below) and must not rely
   * on pointer-only activation. */
  onKeyDown: (e: KeyActivationLike) => void;
  tabIndex: 0;
  role: "button";
  /** Reflects whether this marker is the one currently pinned, so the
   * caller can both expose it to assistive tech and highlight it visually. */
  "aria-pressed": boolean;
}

export interface UseTimelineElementDetailsResult {
  hover: TimelineHoverState | null;
  pinned: TimelineElementDetails | null;
  getMarkerProps: (details: TimelineElementDetails) => MarkerDetailHandlers;
  closePinned: () => void;
}

export function useTimelineElementDetails({
  domainStart,
  domainEnd,
  showDelayMs = HOVER_SHOW_DELAY_MS,
  hideDelayMs = HOVER_HIDE_DELAY_MS,
}: UseTimelineElementDetailsOptions): UseTimelineElementDetailsResult {
  const [hover, setHover] = useState<TimelineHoverState | null>(null);
  const [pinned, setPinned] = useState<TimelineElementDetails | null>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // The currently-shown target's id, kept outside React state: `onPointerEnter`
  // needs to read it synchronously (before its own `setHover` lands) to decide
  // between "start the show delay" and "swap immediately".
  const shownIdRef = useRef<string | null>(null);
  // The marker element that opened the currently-pinned panel, so focus can
  // be returned to it once the panel closes (Esc, close button, or toggle).
  const triggerRef = useRef<EventTarget | null>(null);

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const hideNow = useCallback(() => {
    clearTimer();
    shownIdRef.current = null;
    setHover(null);
  }, [clearTimer]);

  // A pan/zoom moves everything under the cursor; don't leave a stale card up.
  useEffect(() => {
    hideNow();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [domainStart, domainEnd]);

  useEffect(() => clearTimer, [clearTimer]);

  const closePinned = useCallback(() => {
    setPinned(null);
    const el = triggerRef.current;
    triggerRef.current = null;
    if (el instanceof HTMLElement && document.contains(el)) {
      el.focus();
    }
  }, []);

  // Escape closes the pinned panel from anywhere — it doesn't need to be
  // focused inside the panel, matching how Esc dismisses any other
  // dismissible overlay (menu, dialog).
  useEffect(() => {
    if (!pinned) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") closePinned();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pinned]);

  const getMarkerProps = useCallback(
    (details: TimelineElementDetails): MarkerDetailHandlers => {
      const onPointerEnter = (e: PointerLike) => {
        clearTimer();
        const pos = { x: e.clientX, y: e.clientY };
        if (shownIdRef.current !== null) {
          // A card is already showing (or mid hide-grace) — swap straight to
          // the new target so adjacent markers hand off without a blank gap.
          shownIdRef.current = details.id;
          setHover({ details, ...pos });
          return;
        }
        timerRef.current = setTimeout(() => {
          timerRef.current = null;
          shownIdRef.current = details.id;
          setHover({ details, ...pos });
        }, showDelayMs);
      };

      const onPointerMove = (e: PointerLike) => {
        setHover((h) => (h && h.details.id === details.id ? { ...h, x: e.clientX, y: e.clientY } : h));
      };

      const onPointerLeave = () => {
        if (shownIdRef.current !== details.id) {
          // Was still pending (never actually shown) — just cancel it.
          clearTimer();
          return;
        }
        clearTimer();
        timerRef.current = setTimeout(() => {
          timerRef.current = null;
          shownIdRef.current = null;
          setHover(null);
        }, hideDelayMs);
      };

      const onClick = (e?: ActivationLike) => {
        clearTimer();
        if (e?.currentTarget instanceof HTMLElement) {
          triggerRef.current = e.currentTarget;
        }
        // Re-clicking the already-pinned element toggles the panel closed
        // rather than re-pinning it — using the updater form avoids a stale
        // `pinned` closure since this callback isn't recreated on pin changes.
        setPinned((prev) => (prev?.id === details.id ? null : details));
      };

      const onKeyDown = (e: KeyActivationLike) => {
        if (e.key === "Enter" || e.key === " " || e.key === "Spacebar") {
          e.preventDefault();
          onClick(e);
        }
      };

      return {
        onPointerEnter,
        onPointerMove,
        onPointerLeave,
        onClick,
        onKeyDown,
        tabIndex: 0,
        role: "button",
        "aria-pressed": pinned?.id === details.id,
      };
    },
    [clearTimer, showDelayMs, hideDelayMs, pinned],
  );

  return { hover, pinned, getMarkerProps, closePinned };
}
