/**
 * @implements WID-041
 *
 * Pure placement math for the Timeline hover card: anchored to the cursor
 * (not the hovered element's box, unlike the generic `Tooltip.tsx` layer —
 * a marker on a dense timeline can be a couple of pixels wide, too small to
 * anchor a readable card to), offset so the pointer doesn't sit on top of
 * it, and clamped inside the viewport on every edge. Kept separate from the
 * component/hook so it's unit-testable without a browser, mirroring this
 * codebase's split between pure logic and hooks (e.g. viewportInteractions.ts).
 */

export interface CursorPoint {
  x: number;
  y: number;
}

export interface Size {
  width: number;
  height: number;
}

export interface HoverCardPosition {
  top: number;
  left: number;
}

const VIEWPORT_MARGIN = 8;
const CURSOR_GAP = 14;

/** Places `cardSize` near `cursor`, preferring below-right, flipping to
 * above/left when there isn't room, and always clamping the result so the
 * card stays fully inside `viewport`. */
export function computeHoverCardPosition(
  cursor: CursorPoint,
  cardSize: Size,
  viewport: Size,
): HoverCardPosition {
  const fitsRight = cursor.x + CURSOR_GAP + cardSize.width <= viewport.width - VIEWPORT_MARGIN;
  const rawLeft = fitsRight ? cursor.x + CURSOR_GAP : cursor.x - CURSOR_GAP - cardSize.width;

  const fitsBelow = cursor.y + CURSOR_GAP + cardSize.height <= viewport.height - VIEWPORT_MARGIN;
  const rawTop = fitsBelow ? cursor.y + CURSOR_GAP : cursor.y - CURSOR_GAP - cardSize.height;

  const maxLeft = Math.max(viewport.width - cardSize.width - VIEWPORT_MARGIN, VIEWPORT_MARGIN);
  const maxTop = Math.max(viewport.height - cardSize.height - VIEWPORT_MARGIN, VIEWPORT_MARGIN);

  return {
    left: Math.min(Math.max(rawLeft, VIEWPORT_MARGIN), maxLeft),
    top: Math.min(Math.max(rawTop, VIEWPORT_MARGIN), maxTop),
  };
}
