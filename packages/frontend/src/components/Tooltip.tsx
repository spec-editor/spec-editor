"use client";

/**
 * Tooltip — a single, global, event-delegated tooltip layer.
 *
 * Owner request: hover pop-ups describing what each button/control does,
 * shown after a short delay so they don't flash on every incidental mouse
 * pass. `TOOLTIP_DELAY_MS` below is that delay, in one place so it can be
 * retuned without touching the event logic.
 *
 * ── Delay decision ────────────────────────────────────────────────────
 * The owner suggested "1.5 sec (or maybe there is another UX standard)".
 * 1000ms was chosen instead: it matches the browser's own native `title`
 * tooltip delay and macOS help-tag delay, both of which users already
 * associate with "hover a control to learn what it does" — Material
 * Design and the Windows Fluent guidelines use a snappier 400-500ms, but
 * that reads as twitchy for descriptive (not just label-echoing) text at
 * up to 140 characters. 1000ms is the middle ground, and it's a single
 * exported constant so the owner can retune it later without touching
 * any event-handling logic.
 *
 * ── How it works ──────────────────────────────────────────────────────
 * One `<TooltipLayer />` is mounted once (in `pages/_app.tsx`) and listens
 * on `document` — it does NOT need a listener wired to every tooltippable
 * element. Any element anywhere in the app that carries a `data-tip="..."`
 * attribute becomes tooltippable automatically: hovering it (or focusing it
 * with the keyboard) starts a `TOOLTIP_DELAY_MS` timer; if the pointer/focus
 * is still there when it fires, a small dark popover renders below the
 * element (flipped above if there's no room), clamped to the viewport.
 *
 * @implements CON-004 — the sidebar's truncated-label tooltip is this same
 * layer, not a second mechanism: its clauses 2 (`TOOLTIP_DELAY_MS`), 4
 * (dismissal, including `hideTooltip()` for a row that unmounts under the
 * pointer), 5 (one viewport-fixed layer at the app root, `computeTooltipPosition`)
 * and 7 (`role="tooltip"` + `aria-describedby`) are implemented here, with
 * `TruncatedLabel.tsx` deciding which labels are clipped enough to get one.
 *
 * @implements CON-052 — a tap (touch pointerdown) on a `data-tip` element
 * opens its tooltip at once, so dashboard figures explain themselves on
 * touch as well as on hover and focus; a tap elsewhere closes it.
 *
 * Hides immediately (no delay) on: mouseout/blur off the target, Escape,
 * any scroll (capture phase, so it also catches scrolling inside a nested
 * panel, not just the window), and mousedown (so clicking a control doesn't
 * leave its tooltip lingering over whatever appears next).
 */
import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";

/** Single tunable knob for the hover/focus delay before a tooltip appears. */
export const TOOLTIP_DELAY_MS = 1000;

/** The attribute that makes an element (and its descendants, via bubbling +
 * `closest`) tooltippable. Read this constant rather than the literal
 * string when adding new call sites. */
export const TOOLTIP_ATTR = "data-tip";

/** Event a tooltippable element dispatches when it is about to disappear
 * while it may still be the pending/shown target — see `hideTooltip()`. */
export const TOOLTIP_HIDE_EVENT = "spec-editor:tooltip-hide";

/**
 * Ask the layer to drop any pending/shown tooltip.
 *
 * The layer hides on mouseout/blur/scroll/mousedown/Escape, but a target
 * can also simply STOP EXISTING — a tree row unmounted by a background
 * refresh while the pointer rests on it never fires `mouseout`, which
 * would leave its tooltip floating over whatever re-rendered in its
 * place. Components that own such rows call this from their unmount
 * cleanup, passing their own element so an unrelated row's tooltip is
 * left alone (omit it to hide unconditionally).
 */
export function hideTooltip(el?: HTMLElement | null) {
  if (typeof document === "undefined") return;
  document.dispatchEvent(new CustomEvent(TOOLTIP_HIDE_EVENT, { detail: el ?? null }));
}

const VIEWPORT_MARGIN = 8;
const TARGET_GAP = 8;

export interface Rect {
  top: number;
  left: number;
  width: number;
  height: number;
}

export interface Size {
  width: number;
  height: number;
}

export interface TooltipPosition {
  top: number;
  left: number;
  placement: "above" | "below";
}

/**
 * Pure positioning helper (exported for unit testing without rendering the
 * component): places the tooltip centered below `targetRect` by default,
 * flips above it when there isn't room below but there is above, and always
 * clamps the final box inside the viewport with an `VIEWPORT_MARGIN` gutter
 * so it's never partly off-screen.
 */
export function computeTooltipPosition(
  targetRect: Rect,
  tooltipSize: Size,
  viewport: Size,
): TooltipPosition {
  const spaceBelow = viewport.height - (targetRect.top + targetRect.height);
  const spaceAbove = targetRect.top;
  const fitsBelow = spaceBelow >= tooltipSize.height + TARGET_GAP;
  const fitsAbove = spaceAbove >= tooltipSize.height + TARGET_GAP;
  const placement: "above" | "below" = !fitsBelow && fitsAbove ? "above" : "below";

  const rawTop =
    placement === "below"
      ? targetRect.top + targetRect.height + TARGET_GAP
      : targetRect.top - tooltipSize.height - TARGET_GAP;
  const maxTop = Math.max(viewport.height - tooltipSize.height - VIEWPORT_MARGIN, VIEWPORT_MARGIN);
  const top = Math.min(Math.max(rawTop, VIEWPORT_MARGIN), maxTop);

  const rawLeft = targetRect.left + targetRect.width / 2 - tooltipSize.width / 2;
  const maxLeft = Math.max(viewport.width - tooltipSize.width - VIEWPORT_MARGIN, VIEWPORT_MARGIN);
  const left = Math.min(Math.max(rawLeft, VIEWPORT_MARGIN), maxLeft);

  return { top, left, placement };
}

/** Closest ancestor (inclusive) carrying a non-empty `data-tip`, or `null`. */
function findTipTarget(node: EventTarget | null): HTMLElement | null {
  if (!(node instanceof Element)) return null;
  const el = node.closest(`[${TOOLTIP_ATTR}]`) as HTMLElement | null;
  if (!el) return null;
  return el.getAttribute(TOOLTIP_ATTR) ? el : null;
}

interface TooltipState {
  visible: boolean;
  text: string;
  pos: TooltipPosition;
}

const INITIAL_STATE: TooltipState = {
  visible: false,
  text: "",
  pos: { top: 0, left: 0, placement: "below" },
};

/**
 * Mount exactly one of these (in `pages/_app.tsx`, inside `McpProvider`).
 * Renders nothing until a `data-tip`-carrying element has been hovered or
 * focused for `TOOLTIP_DELAY_MS`.
 */
export function TooltipLayer() {
  const [state, setState] = useState<TooltipState>(INITIAL_STATE);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // The element currently pending (timer running) or shown — also doubles
  // as the guard against re-scheduling on every bubbled mouseover as the
  // pointer moves between a control's own descendants.
  const activeElRef = useRef<HTMLElement | null>(null);
  const describedElRef = useRef<HTMLElement | null>(null);
  const tooltipRef = useRef<HTMLDivElement | null>(null);
  const tooltipId = useId();
  // Set by a touch tap that opened a tooltip, so the compatibility
  // mousedown the browser fires right after it does not close it again.
  const tapRef = useRef(false);

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const hideNow = useCallback(() => {
    clearTimer();
    activeElRef.current = null;
    if (describedElRef.current) {
      describedElRef.current.removeAttribute("aria-describedby");
      describedElRef.current = null;
    }
    setState((s) => (s.visible ? { ...s, visible: false } : s));
  }, [clearTimer]);

  const showFor = useCallback(
    (el: HTMLElement) => {
      const tip = el.getAttribute(TOOLTIP_ATTR);
      if (!tip) return;
      const rect = el.getBoundingClientRect();
      const size = tooltipRef.current
        ? { width: tooltipRef.current.offsetWidth, height: tooltipRef.current.offsetHeight }
        : { width: 0, height: 0 };
      const pos = computeTooltipPosition(
        rect,
        size,
        { width: window.innerWidth, height: window.innerHeight },
      );
      el.setAttribute("aria-describedby", tooltipId);
      describedElRef.current = el;
      setState({ visible: true, text: tip, pos });
    },
    [tooltipId],
  );

  const scheduleFor = useCallback(
    (el: HTMLElement) => {
      if (activeElRef.current === el) return; // already pending/shown for this exact target
      clearTimer();
      activeElRef.current = el;
      timerRef.current = setTimeout(() => {
        timerRef.current = null;
        showFor(el);
      }, TOOLTIP_DELAY_MS);
    },
    [clearTimer, showFor],
  );

  // Re-measure once the tooltip has actually mounted (its first render used
  // a zero-size guess) and correct the position — guarded so this doesn't
  // loop: it only ever fires again when `visible`/`text` change, not when
  // this effect's own `setState` below only touches `pos`.
  useLayoutEffect(() => {
    if (!state.visible || !tooltipRef.current || !activeElRef.current) return;
    const rect = activeElRef.current.getBoundingClientRect();
    const size = { width: tooltipRef.current.offsetWidth, height: tooltipRef.current.offsetHeight };
    const pos = computeTooltipPosition(rect, size, { width: window.innerWidth, height: window.innerHeight });
    setState((s) => {
      if (!s.visible) return s;
      if (s.pos.top === pos.top && s.pos.left === pos.left && s.pos.placement === pos.placement) return s;
      return { ...s, pos };
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state.visible, state.text]);

  useEffect(() => {
    function onMouseOver(e: MouseEvent) {
      const el = findTipTarget(e.target);
      if (el) scheduleFor(el);
    }
    function onMouseOut(e: MouseEvent) {
      const el = findTipTarget(e.target);
      if (!el || el !== activeElRef.current) return;
      const related = e.relatedTarget;
      if (related instanceof Node && el.contains(related)) return; // moved to a child, still "inside"
      hideNow();
    }
    function onFocusIn(e: FocusEvent) {
      const el = findTipTarget(e.target);
      if (el) scheduleFor(el);
    }
    function onFocusOut(e: FocusEvent) {
      const el = findTipTarget(e.target);
      if (el && el === activeElRef.current) hideNow();
    }
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") hideNow();
    }
    function onScroll() {
      hideNow();
    }
    function onPointerDown(e: PointerEvent) {
      if (e.pointerType !== "touch") return;
      const el = findTipTarget(e.target);
      if (!el) return hideNow();
      clearTimer();
      activeElRef.current = el;
      tapRef.current = true;
      showFor(el);
    }
    function onMouseDown() {
      if (tapRef.current) {
        tapRef.current = false;
        return;
      }
      hideNow();
    }
    // `hideTooltip(el)` — only acts when `el` is the element this layer is
    // actually pending/showing for (a detail-less event hides either way).
    function onHideRequest(e: Event) {
      const detail = (e as CustomEvent<HTMLElement | null>).detail;
      if (detail && detail !== activeElRef.current) return;
      hideNow();
    }

    document.addEventListener("mouseover", onMouseOver);
    document.addEventListener("mouseout", onMouseOut);
    document.addEventListener("focusin", onFocusIn);
    document.addEventListener("focusout", onFocusOut);
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("scroll", onScroll, true);
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("mousedown", onMouseDown);
    document.addEventListener(TOOLTIP_HIDE_EVENT, onHideRequest);
    return () => {
      clearTimer();
      document.removeEventListener("mouseover", onMouseOver);
      document.removeEventListener("mouseout", onMouseOut);
      document.removeEventListener("focusin", onFocusIn);
      document.removeEventListener("focusout", onFocusOut);
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("scroll", onScroll, true);
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("mousedown", onMouseDown);
      document.removeEventListener(TOOLTIP_HIDE_EVENT, onHideRequest);
    };
  }, [clearTimer, hideNow, scheduleFor, showFor]);

  if (!state.visible) return null;

  return (
    <div
      ref={tooltipRef}
      role="tooltip"
      id={tooltipId}
      className="ui-tooltip"
      data-placement={state.pos.placement}
      style={{ top: state.pos.top, left: state.pos.left }}
    >
      {state.text}
    </div>
  );
}
