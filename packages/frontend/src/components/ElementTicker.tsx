"use client";

import type { KeyboardEvent, MouseEvent } from "react";
import { TOOLTIP_ATTR } from "./Tooltip";

/**
 * ElementTicker — the one shared rendering of an element id that opens the
 * element's details in the right panel.
 *
 * @implements WID-110 — id as text, `data-testid="element-link"`, title on hover
 * (the global tooltip layer), click calls `onSelect(id)`.
 * @implements CON-109 — a native focusable `<button>`: Enter (and Space) fire click.
 * @implements CON-110 — Ctrl/Cmd+click copies the id to the clipboard and does NOT
 * call `onSelect`; the tooltip names this next to the element title.
 */
export interface ElementTickerProps {
  id: string;
  title?: string;
  onSelect: (id: string) => void;
  className?: string;
}

export const ELEMENT_TICKER_COPY_HINT = "Ctrl/Cmd+click copies the id";

export function ElementTicker({ id, title, onSelect, className }: ElementTickerProps) {
  const tip = title ? `${title} — ${ELEMENT_TICKER_COPY_HINT}` : ELEMENT_TICKER_COPY_HINT;

  const handleClick = (e: MouseEvent<HTMLButtonElement>) => {
    if (e.ctrlKey || e.metaKey) {
      e.preventDefault();
      // A denied clipboard write must not surface as an uncaught rejection.
      void navigator.clipboard?.writeText(id).catch(() => {});
      return;
    }
    onSelect(id);
  };

  // Enter is handled here (and its native click suppressed) so it opens exactly once.
  const handleKeyDown = (e: KeyboardEvent<HTMLButtonElement>) => {
    if (e.key !== "Enter") return;
    e.preventDefault();
    onSelect(id);
  };

  return (
    <button
      type="button"
      data-spec-id="WID-110"
      data-testid="element-link"
      {...{ [TOOLTIP_ATTR]: tip }}
      className={className}
      onClick={handleClick}
      onKeyDown={handleKeyDown}
    >
      {id}
    </button>
  );
}
