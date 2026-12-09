/**
 * validationIssueResolution — resolves each validation issue's element id
 * against the current model.
 *
 * @implements WID-059 — "a validation row with an element id is a working
 * link; a row whose id does not resolve against the current model is never
 * rendered as a link (no dead controls) and stays plain text." This module
 * is the pure resolution step: given the issues from a validation result and
 * the set of element ids the current model actually has, it extracts each
 * issue's `element_id` and decides whether it `resolvable` — the UI layer
 * (`ValidationPanel`) only has to branch on that flag, never re-derive it.
 */

/** The subset of a validation issue this module cares about. */
export interface ValidationIssueLike {
  element_id?: string | null;
  [key: string]: unknown;
}

export interface ResolvedValidationIssue<T extends ValidationIssueLike> {
  /** The original issue, unchanged. */
  issue: T;
  /** The issue's element id, or `null` if it didn't carry a non-empty one
   * (WID-059's "a message with no id" case). */
  elementId: string | null;
  /** `true` only when `elementId` is non-empty AND present in
   * `knownElementIds` — the one condition under which WID-059 allows the
   * row to render as a link. */
  resolvable: boolean;
}

/**
 * Resolve every issue's `element_id` against `knownElementIds`.
 *
 * @implements WID-059
 */
export function resolveValidationIssueElementIds<T extends ValidationIssueLike>(
  issues: readonly T[],
  knownElementIds: ReadonlySet<string> | Iterable<string>,
): ResolvedValidationIssue<T>[] {
  const known =
    knownElementIds instanceof Set ? knownElementIds : new Set(knownElementIds);

  return issues.map((issue) => {
    const raw = issue.element_id;
    const elementId = typeof raw === "string" && raw.length > 0 ? raw : null;
    const resolvable = elementId !== null && known.has(elementId);
    return { issue, elementId, resolvable };
  });
}
