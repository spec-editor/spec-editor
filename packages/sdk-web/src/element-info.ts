import type { ElementLike, RectLike } from "./dom-types.ts";

const MAX_TEXT_LENGTH = 200;

/** `role` = explicit `role` attribute, else the lower-cased tag name. */
export function getRole(el: ElementLike): string {
  const explicit = el.getAttribute ? el.getAttribute("role") : null;
  if (explicit && explicit.trim()) return explicit.trim();
  return String(el.tagName || "").toLowerCase();
}

/** Trimmed `innerText` (falling back to `textContent`), capped at 200 chars. */
export function getText(el: ElementLike): string {
  const raw = (el.innerText ?? el.textContent ?? "") || "";
  const trimmed = raw.trim().replace(/\s+/g, " ");
  return trimmed.length > MAX_TEXT_LENGTH ? trimmed.slice(0, MAX_TEXT_LENGTH) : trimmed;
}

/** Integer `{x,y,w,h}` bounds from `getBoundingClientRect()`, if available. */
export function getBounds(el: ElementLike): { x: number; y: number; w: number; h: number } | undefined {
  if (!el.getBoundingClientRect) return undefined;
  let rect: RectLike;
  try {
    rect = el.getBoundingClientRect();
  } catch {
    return undefined;
  }
  if (!rect) return undefined;
  return {
    x: Math.round(rect.x),
    y: Math.round(rect.y),
    w: Math.round(rect.width),
    h: Math.round(rect.height),
  };
}
