/**
 * Labelled counts (CON-161): every count names what it counts and over which
 * set ("12 active of 40 total"). Counts of one kind share one definition here.
 * Pure, no React.
 *
 * @implements CON-161
 */

/** "12 active of 40 total" — `what` names the counted subset, `set` the whole. */
export function countLabel(part: number, what: string, total: number, set = "total"): string {
  return `${part} ${what} of ${total} ${set}`;
}

/** The one definition of an active element: anything not deprecated. */
export const isActive = (e: { status?: string }): boolean => e.status !== "deprecated";

/** Active-of-total label for any list of elements, e.g. sources. */
export function activeCountLabel(elements: { status?: string }[], kind = "elements"): string {
  return countLabel(elements.filter(isActive).length, "active", elements.length, `total ${kind}`);
}
