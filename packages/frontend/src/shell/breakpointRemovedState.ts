/**
 * shell/breakpointRemovedState.ts — the two CON-011 clauses a removal cannot
 * honour from the control that triggered it, because by the time they fall
 * due that control is gone: what happens to the Breakpoint Inspector
 * (WID-020) showing the breakpoint, and what happens to the
 * `?breakpoint=<id>` link that opened it.
 *
 * Both ends of that link live here, so they cannot disagree about which
 * parameter names a breakpoint:
 *
 *   - the near end — a confirmed removal closes the inspector showing that
 *     breakpoint and drops the parameter from the address bar in place;
 *   - the far end — a link captured BEFORE the removal (bookmarked, pasted,
 *     replayed from history) still opens: removal is a DETACH, the record is
 *     retained with `lifecycle_state = removed` (FIE-022), so the inspector
 *     answers it with a read-only "This breakpoint was removed" state over
 *     that retained record rather than with a 404.
 *
 * @implements CON-011 — the inspector clause ("if the Breakpoint Inspector
 * is showing the removed breakpoint, it closes and the `?breakpoint=<id>`
 * query parameter is cleared from the URL"), the deep-link clause
 * ("deep-linking to a removed breakpoint does not 404: the inspector renders
 * a read-only 'This breakpoint was removed' state showing its retained
 * context"), and the no-undo clause as it reaches the UI: this module offers
 * no restore/undo affordance and hands every mutating control the same
 * disabled props, so a removed record has no way back onto the board.
 *
 * The rest of CON-011's outcome — the card leaving the Breakpoints Column in
 * every lifecycle filter, the inbox count and the WID-022 badge dropping it —
 * is the board's own projection over `lifecycle_state`, not this module's.
 */

import { REMOVED_LIFECYCLE_STATE, type BreakpointRecordLifecycleState } from "./breakpointRemoval";

/** CON-011's own spelling of the deep link. The shell router's generic
 * `?element=<id>` is a different parameter with a different owner; this one
 * names a breakpoint, so only the breakpoint inspector answers it. */
export const BREAKPOINT_DEEP_LINK_PARAM = "breakpoint";

/** Whether a retained record is a removed one — the single condition that
 * puts the inspector into its read-only state. `removed` is terminal
 * (FIE-022), which is why nothing here offers a transition out of it. */
export function isRemovedBreakpoint(state: BreakpointRecordLifecycleState): boolean {
  return state === REMOVED_LIFECYCLE_STATE;
}

/**
 * The breakpoint a `location.search`-shaped string deep-links to, or `null`
 * when it names none. An empty value (`?breakpoint=`) counts as none.
 */
export function breakpointFromSearch(search: string): string | null {
  if (!search) return null;
  return new URLSearchParams(search).get(BREAKPOINT_DEEP_LINK_PARAM) || null;
}

/**
 * `search` without the deep link to `breakpointId`. Every other parameter —
 * `?view=`, and anything else the shell carries — is kept, in order, and a
 * `?breakpoint=` naming some OTHER breakpoint is left alone: only the link
 * to the breakpoint that was just removed goes.
 */
export function searchWithoutBreakpoint(search: string, breakpointId: string): string {
  if (!search || !breakpointId) return search;
  const params = new URLSearchParams(search);
  if (params.get(BREAKPOINT_DEEP_LINK_PARAM) !== breakpointId) return search;
  params.delete(BREAKPOINT_DEEP_LINK_PARAM);
  const rest = params.toString();
  return rest ? `?${rest}` : "";
}

/** The slice of `window` the deep-link clearing touches, so a caller (and a
 * test) can hand in any location/history pair. */
export type DeepLinkWindow = Pick<Window, "location" | "history">;

function defaultDeepLinkWindow(): DeepLinkWindow | null {
  return typeof window === "undefined" ? null : window;
}

/**
 * Drop `breakpointId`'s deep link from the address bar, in place: same
 * history entry, no navigation and therefore no navigation error
 * (`history.replaceState`), and a no-op when the URL does not name this
 * breakpoint at all. Best-effort — a host without a usable History API just
 * keeps the URL rather than failing a removal that is already committed.
 */
export function clearBreakpointDeepLink(
  breakpointId: string,
  win: DeepLinkWindow | null = defaultDeepLinkWindow(),
): void {
  const location = win?.location;
  const history = win?.history;
  if (!location || typeof history?.replaceState !== "function") return;
  const next = searchWithoutBreakpoint(location.search, breakpointId);
  if (next === location.search) return;
  try {
    history.replaceState(history.state, "", `${location.pathname}${next}${location.hash}`);
  } catch {
    // Locked-down History API in some embeddings — see above.
  }
}

/** What the inspector does about a confirmed removal. */
export interface InspectorRemovalOutcome {
  /** The breakpoint the inspector shows afterwards — `null` once it closed. */
  openBreakpointId: string | null;
  /** Whether it was showing the removed breakpoint and therefore closed. */
  closed: boolean;
  /** Whether the `?breakpoint=<id>` parameter was on the URL and is now off. */
  deepLinkCleared: boolean;
}

/**
 * The inspector half of CON-011's outcome, in one call the board makes from
 * wherever the removal was confirmed (card menu or inspector header alike):
 * the inspector showing the removed breakpoint closes, and the URL stops
 * naming it.
 *
 * The two are decided independently on purpose. Clearing is keyed on the URL
 * naming this very breakpoint rather than on what is open, so a link to a
 * breakpoint removed from somewhere else on the board goes too; and an
 * inspector open on a DIFFERENT breakpoint stays open, since nothing about
 * it changed.
 */
export function applyRemovalToInspector(
  openBreakpointId: string | null,
  removedId: string,
  win: DeepLinkWindow | null = defaultDeepLinkWindow(),
): InspectorRemovalOutcome {
  const linked = breakpointFromSearch(win?.location?.search ?? "") === removedId;
  clearBreakpointDeepLink(removedId, win);
  const closed = openBreakpointId === removedId;
  return {
    openBreakpointId: closed ? null : openBreakpointId,
    closed,
    deepLinkCleared: linked,
  };
}

/** The heading the read-only state opens with — CON-011's words, so a stale
 * link says what happened rather than what is missing. */
export const BREAKPOINT_REMOVED_HEADING = "This breakpoint was removed";

/** What is still on screen under that heading, and that nothing puts it
 * back: the copy that makes the absence of a restore control legible instead
 * of looking like a missing feature. */
export const BREAKPOINT_REMOVED_NOTE =
  "Its captured context, transcript and occurrence history are kept below, read-only. " +
  "Removal cannot be undone from the board.";

/** Why every control of a removed breakpoint's inspector is disabled — the
 * panel is a record, not a workspace. */
export const READ_ONLY_TIP = "This breakpoint was removed — it is read-only.";

/** The props each mutating control (binding Confirm/Reject, the dialogue
 * composer, Formulate, …) carries in the read-only state: disabled for the
 * pointer AND for assistive tech, with one tooltip saying why. Handed out
 * from here so no surface can disable one control and forget another. */
export function readOnlyControlProps(): {
  disabled: true;
  "aria-disabled": true;
  "data-tip": string;
} {
  return { disabled: true, "aria-disabled": true, "data-tip": READ_ONLY_TIP };
}

/** One row of the retained captured context (screen, element, state
 * snapshot, …) — label/value as it was captured, rendered as text. */
export interface RemovedContextRow {
  label: string;
  value: string;
}

/** One turn of the retained dialogue transcript. */
export interface RemovedTranscriptTurn {
  id: string;
  author: string;
  text: string;
}

/** One entry of the retained occurrence history: when the breakpoint was
 * hit, and anything the capture noted about that hit. */
export interface RemovedOccurrence {
  id: string;
  at: string;
  note?: string;
}

/**
 * The retained record a `?breakpoint=<id>` link to a removed breakpoint
 * resolves to. Every field is what storage still holds — a removal writes
 * `lifecycle_state` and nothing else (FIE-022), so this is the capture
 * unchanged, and the inspector's job is to show it, not to reconstruct it.
 */
export interface RemovedBreakpointRecord {
  id: string;
  title: string;
  /** Screen/element/state snapshot rows, in capture order. */
  capturedContext: RemovedContextRow[];
  /** The capture's screenshot, or `null`/absent when none was taken. */
  screenshotUrl?: string | null;
  transcript: RemovedTranscriptTurn[];
  occurrences: RemovedOccurrence[];
}
