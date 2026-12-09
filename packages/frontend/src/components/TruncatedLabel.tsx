"use client";

/**
 * TruncatedLabel — one ellipsized sidebar-tree label that reveals its full
 * text on hover — every label in the left sidebar column: WID-013's tab
 * bar/headers/badges and the WID-014 / WID-015 / WID-016 trees inside it.
 *
 * @implements CON-004 — the shared "Truncated Label Tooltip (Left Sidebar)"
 * control: clauses 1/3 (clip + lazy overflow measurement), 4 (unmount
 * dismissal) and 7 (no ARIA of its own). Clauses 2/5/6 live in the shared
 * `Tooltip.tsx` layer this delegates to.
 *
 * Sidebar tree rows are narrow, so titles/labels are clipped with a CSS
 * `text-overflow: ellipsis`. This component gives every such label the
 * SAME delayed hover pop-up the toolbar buttons already use — it does not
 * implement a second tooltip of its own: it just puts `Tooltip.tsx`'s
 * `TOOLTIP_ATTR` (`data-tip`) on the label, which the single global
 * `<TooltipLayer />` picks up by event delegation, with the standard
 * `TOOLTIP_DELAY_MS` delay.
 *
 * ── Why the attribute is set imperatively ─────────────────────────────
 * A tooltip on a label that ISN'T actually clipped is pure noise (it
 * would just repeat text already fully visible), so the tip is attached
 * only when the label really overflows. Overflow is measured the cheap
 * way — `scrollWidth > clientWidth` — and measured LAZILY, on the
 * `mouseover`/`focus` that could start a tooltip, rather than on mount or
 * from a `ResizeObserver`: a tree re-renders on every background refresh
 * and can hold hundreds of rows, and a layout read per row per render is
 * exactly the cost this avoids.
 *
 * That measurement has to land BEFORE the layer's own `document`-level
 * `mouseover` listener reads the attribute, which is why it is written
 * straight onto the node instead of through React state: React's
 * handlers run on the root container, which is inside `document`, so this
 * handler always fires first on the same event, whereas a `setState`
 * would only take effect a render later — i.e. never for the hover that
 * is already in flight. Nothing in JSX declares `data-tip` on this
 * element, so React never fights these writes.
 *
 * Accessibility (CON-004 clause 7): the clipping is CSS-only, so the DOM
 * text — the label's own accessible name, and that of the row containing
 * it — is already the complete string, and nothing here writes ARIA of
 * its own. Mirroring the text into an `aria-label` was deliberately
 * dropped: it only repeats the text node, and being written imperatively
 * on hover it would go stale the moment a background refresh changed the
 * row's title without a fresh hover. The only ARIA involved is the
 * layer's own `role="tooltip"` + transient `aria-describedby`. A native
 * `title` is deliberately NOT used — it would show the browser's own
 * pop-up on top of the app's, and the requirement asks for the shared
 * primitive rather than a bare `title`.
 */
import { useCallback, useEffect, useRef, type HTMLAttributes, type Ref } from "react";
import { hideTooltip, TOOLTIP_ATTR } from "@/components/Tooltip";

/** Sub-pixel slack: a label whose text fits exactly can report a
 * `scrollWidth` a fraction wider than its `clientWidth` at some zoom
 * levels, and that must not count as truncation. */
const CLIP_TOLERANCE_PX = 1;

/** Cheap, layout-read-only truncation test (exported for unit tests). */
export function isClipped(el: HTMLElement): boolean {
  return el.scrollWidth > el.clientWidth + CLIP_TOLERANCE_PX;
}

export interface TruncationTipProps<T extends HTMLElement> {
  ref: Ref<T>;
  onMouseOver: () => void;
  onFocus: () => void;
}

/**
 * The hook behind `TruncatedLabel`, for labels that can't be a plain
 * `<span>` of text (a row that composes several nodes, say). Spread the
 * result onto the element whose text is `text`.
 */
export function useTruncationTip<T extends HTMLElement = HTMLSpanElement>(
  text: string,
): TruncationTipProps<T> {
  const ref = useRef<T | null>(null);
  // The node currently carrying our tip — also the unmount-cleanup
  // handle, since React may have detached `ref` by then.
  const taggedRef = useRef<HTMLElement | null>(null);

  const sync = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    if (text && isClipped(el)) {
      el.setAttribute(TOOLTIP_ATTR, text);
      taggedRef.current = el;
    } else if (taggedRef.current) {
      el.removeAttribute(TOOLTIP_ATTR);
      taggedRef.current = null;
    }
  }, [text]);

  // No timers or listeners of our own to tear down (the layer owns both);
  // what DOES leak without this is the tooltip of a row that vanishes
  // under the pointer during a background refresh — it never gets a
  // `mouseout`, so the layer has to be told. Hiding is scoped to our own
  // element, so unmounting one row can't dismiss another's tooltip.
  useEffect(
    () => () => {
      if (taggedRef.current) {
        hideTooltip(taggedRef.current);
        taggedRef.current = null;
      }
    },
    [],
  );

  return { ref, onMouseOver: sync, onFocus: sync };
}

export interface TruncatedLabelProps
  extends Omit<HTMLAttributes<HTMLSpanElement>, "children" | "title" | "onMouseOver" | "onFocus"> {
  /** The full, untruncated label — rendered as-is (CSS does the
   * clipping) and used verbatim as the tooltip's text. */
  text: string;
}

export function TruncatedLabel({ text, ...rest }: TruncatedLabelProps) {
  const tip = useTruncationTip<HTMLSpanElement>(text);
  return (
    <span data-spec-id="CON-004" {...rest} {...tip}>
      {text}
    </span>
  );
}
