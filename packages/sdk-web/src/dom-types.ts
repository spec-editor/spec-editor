/**
 * Minimal structural interfaces for the DOM shapes the SDK needs.
 *
 * Real browser `Element`/`HTMLElement` objects satisfy these structurally,
 * so production code can pass them straight through. Unit tests build plain
 * object literals (fake DOM) that implement the same shape, with no jsdom
 * or browser runtime required.
 */

/** Rectangle shape compatible with `DOMRect` (and plain object fakes). */
export interface RectLike {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** The minimal element shape used by the CSS path builder and spec-id resolver. */
export interface ElementLike {
  tagName: string;
  id?: string | null;
  className?: string | null;
  parentElement?: ElementLike | null;
  children?: ArrayLike<ElementLike>;
  getAttribute?(name: string): string | null;
  getBoundingClientRect?(): RectLike;
  textContent?: string | null;
  /** Only present on `HTMLElement` in real DOM; optional here for fakes/SVG. */
  innerText?: string | null;
}
