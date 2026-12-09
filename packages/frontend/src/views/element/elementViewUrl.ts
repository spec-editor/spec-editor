"use client";

/**
 * @implements COM-510
 *
 * URL persistence for the selected element's view (`?element=&time=&media=&
 * window=`) — a direct link must reproduce the same view: the same
 * element, the same point on the time axis (`design`/`run`), the same
 * point on the media axis (`text`/`image`/`dynamic`) and the same
 * observation window. `time`/`media` mirror the currently active view's own
 * axis position (`components/ViewSwitcher.tsx`'s `axisOfView`/`viewForAxes`
 * — this module never invents a second axis source of truth); `window` is
 * an opaque string this module only carries through the URL (the widget
 * that lets the user pick an observation window supplies/consumes it).
 *
 * `replaceState`, not `push`: switching an axis or the window refines the
 * current view rather than opening a new navigable place (same reasoning
 * as `views/inbox/inboxFilterUrl.ts`).
 */
import { useCallback, useState } from "react";
import {
  allAxisViews,
  axisEligibleViews,
  axisOfView,
  viewForAxes,
  type MediaAxis,
  type TimeAxis,
  type ViewMode,
} from "@/components/ViewSwitcher";

const ELEMENT_PARAM = "element";
const TIME_PARAM = "time";
const MEDIA_PARAM = "media";
const WINDOW_PARAM = "window";

export const DEFAULT_OBSERVATION_WINDOW = "24h";

export interface ElementViewUrlState {
  elementId: string | null;
  timeAxis: TimeAxis | null;
  mediaAxis: MediaAxis | null;
  window: string;
}

function isTimeAxis(value: string | null): value is TimeAxis {
  return value === "design" || value === "run";
}

function isMediaAxis(value: string | null): value is MediaAxis {
  return value === "text" || value === "image" || value === "dynamic";
}

/** Parse `?element=&time=&media=&window=` out of a `location.search`-shaped
 * string. Every field is independent: an absent or unrecognized `time`/
 * `media` value parses as `null` (the current view's own axis is left
 * untouched) rather than falling back to a guessed default; `window` falls
 * back to `DEFAULT_OBSERVATION_WINDOW` when absent, since an opaque window
 * value has no "invalid" to detect. */
export function parseElementViewParams(search: string): ElementViewUrlState {
  const params = new URLSearchParams(search);
  const time = params.get(TIME_PARAM);
  const media = params.get(MEDIA_PARAM);
  const window = params.get(WINDOW_PARAM);
  return {
    elementId: params.get(ELEMENT_PARAM) || null,
    timeAxis: isTimeAxis(time) ? time : null,
    mediaAxis: isMediaAxis(media) ? media : null,
    window: window || DEFAULT_OBSERVATION_WINDOW,
  };
}

/** Resolve `?time=&media=` (as parsed above) against whatever views are
 * currently registered into a concrete view id — `null` when neither axis
 * param was present (nothing to resolve) or no view is registered at all. */
export function resolveViewFromAxisParams(parsed: ElementViewUrlState, currentView: ViewMode): ViewMode | null {
  const r = resolveView(parsed, currentView, false);
  return r === "pending" ? null : r;
}

/** @implements COM-669 — resolve_view: while views are still loading, a cell
 * with no exact registered view is `"pending"` (the caller keeps the address
 * and shows a loading state); only once loading has finished does it pick an
 * alternative cell. */
export function resolveView(
  parsed: ElementViewUrlState,
  currentView: ViewMode,
  loading: boolean,
): ViewMode | "pending" | null {
  if (!parsed.timeAxis && !parsed.mediaAxis) return null;
  // @implements CON-115 — the Inbox is not a view of any time x media pair:
  // an axis address never resolves to it, nor keeps it as the current view.
  const views = axisEligibleViews();
  const current = axisOfView(views, currentView);
  const timeAxis = parsed.timeAxis ?? current.timeAxis;
  const mediaAxis = parsed.mediaAxis ?? current.mediaAxis;
  // @implements WID-040 — a reload keeps the tab of the cell that was open
  // (e.g. «Agents»), not the cell's first tab.
  if (views.some((v) => v.id === currentView) && current.timeAxis === timeAxis && current.mediaAxis === mediaAxis) {
    return currentView;
  }
  const exact = views.find((v) => v.timeAxis === timeAxis && v.mediaAxis === mediaAxis);
  if (exact) return exact.id;
  if (loading) return "pending";
  return viewForAxes(views, timeAxis, mediaAxis, parsed.timeAxis ? "time" : "media");
}

/** Apply the given element/view/window onto `currentSearch` (any other
 * params already on it are preserved untouched). `viewMode` is resolved to
 * its own `time`/`media` axis position via the live registry. */
export function serializeElementViewParams(
  state: { elementId: string | null; viewMode: ViewMode; window: string; axis?: { timeAxis: TimeAxis; mediaAxis: MediaAxis } },
  currentSearch = "",
): string {
  const params = new URLSearchParams(currentSearch);
  if (state.elementId) {
    params.set(ELEMENT_PARAM, state.elementId);
  } else {
    params.delete(ELEMENT_PARAM);
  }
  const axis = state.axis ?? axisOfView(allAxisViews(), state.viewMode);
  params.set(TIME_PARAM, axis.timeAxis);
  params.set(MEDIA_PARAM, axis.mediaAxis);
  params.set("view", state.viewMode);
  params.set(WINDOW_PARAM, state.window || DEFAULT_OBSERVATION_WINDOW);
  const serialized = params.toString();
  return serialized ? `?${serialized}` : "";
}

/** @implements COM-510 — view_state_from_url: read `{elementId, timeAxis,
 * mediaAxis, window}` off `win.location.search`; never throws. */
export function viewStateFromUrl(win: Window = window): ElementViewUrlState {
  if (!win?.location) return { elementId: null, timeAxis: null, mediaAxis: null, window: DEFAULT_OBSERVATION_WINDOW };
  return parseElementViewParams(win.location.search);
}

/** @implements COM-510 — view_state_to_url: write the element/view/window
 * onto the URL (`pushState` on an element or view change, `replaceState` on
 * a refinement); silently no-ops if the History API is unavailable. */
export function viewStateToUrl(
  state: { elementId: string | null; viewMode: ViewMode; window: string; axis?: { timeAxis: TimeAxis; mediaAxis: MediaAxis } },
  win: Window = window,
): void {
  if (!win?.history?.replaceState || !win.location) return;
  const nextSearch = serializeElementViewParams(state, win.location.search);
  const nextUrl = `${win.location.pathname}${nextSearch}${win.location.hash}`;
  // @implements COM-510 @implements REQ-178 — a change of the open view (Traces ↔ Model, `view=trace`/`view=atlas`) is a new
  // navigable place, so Back returns to the previous view; any other refinement replaces the entry.
  // @implements COM-1837 — push_element_history: opening an element or moving to another one is a new entry
  // too; a filter, window or axis refinement within the same element and view replaces the current entry.
  const current = new URLSearchParams(win.location.search);
  const viewChanged = current.get("view") !== state.viewMode;
  const elementChanged = (current.get(ELEMENT_PARAM) || null) !== (state.elementId || null);
  const hadView = current.has("view");
  try {
    if ((viewChanged || elementChanged) && hadView) win.history.pushState(win.history.state, "", nextUrl);
    else win.history.replaceState(win.history.state, "", nextUrl);
  } catch {
    // Locked-down History API in some embeddings — the view still applies
    // for the current session, it just won't survive a copied link there.
  }
}

/** React state for the observation window alone: hydrated once from the
 * URL on mount, written back (together with the current element/view) on
 * every change. Axis (`time`/`media`) changes go through the existing
 * `viewMode` state (`AxisMatrix`/`setViewMode`) — this hook only owns
 * `window`, and callers re-sync the full URL (element + view + window)
 * whenever any of the three changes; see `pages/index.tsx`. */
export function useObservationWindowUrlState(
  win: Window | undefined = typeof window === "undefined" ? undefined : window,
): [string, (next: string) => void] {
  const [windowValue, setWindowValue] = useState<string>(() =>
    win ? viewStateFromUrl(win).window : DEFAULT_OBSERVATION_WINDOW,
  );

  const setWindow = useCallback((next: string) => {
    setWindowValue(next);
  }, []);

  return [windowValue, setWindow];
}
