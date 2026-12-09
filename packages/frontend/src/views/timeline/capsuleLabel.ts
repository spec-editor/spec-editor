/**
 * @implements WID-038
 *
 * Label truncation for Timeline capsules: zoomed out, a capsule can be only
 * a few pixels wide — far too narrow for its version/hash or run label.
 * Below `minWidthPx` the label is dropped entirely (the full text is still
 * available via the hover/pinned details widget, WID-041) rather than
 * showing one illegible character; above that it's cut to fit with an
 * ellipsis, never overflowing the capsule.
 *
 * Character-count estimation (`avgCharPx`) is used instead of a DOM
 * measurement pass so this stays a pure, cheap function callable for every
 * capsule on every render.
 */

const AVG_CHAR_PX_DEFAULT = 6.5;
const ELLIPSIS = "…";

export interface TruncateCapsuleLabelOptions {
  /** Average rendered character width, in px. Default tuned for the
   * Timeline's 0.75em label font. */
  avgCharPx?: number;
  /** Capsule widths below this many px show no label at all. Default: two
   * average characters — not enough to show anything meaningful. */
  minWidthPx?: number;
}

export function truncateCapsuleLabel(
  label: string,
  widthPx: number,
  options: TruncateCapsuleLabelOptions = {},
): string {
  const avgCharPx = options.avgCharPx ?? AVG_CHAR_PX_DEFAULT;
  const minWidthPx = options.minWidthPx ?? avgCharPx * 2;
  if (widthPx < minWidthPx || label.length === 0) return "";

  const maxChars = Math.max(1, Math.floor(widthPx / avgCharPx));
  if (label.length <= maxChars) return label;
  if (maxChars <= 1) return ELLIPSIS;
  return label.slice(0, maxChars - 1) + ELLIPSIS;
}
