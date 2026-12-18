"use client";

/**
 * ViewSwitcher — the app's two-row navigation model (UX audit fix,
 * 2026-09-20: "the same buttons move to different places while you
 * navigate to different modes — this is an antipattern", Nielsen H4).
 * Axis navigation lives in one fixed-position component:
 *
 *   - `AxisMatrix` (WID-012, `AxisMatrix.tsx`) — the PRIMARY navigation (`.appbar`,
 *     row 1): the two axes ("time", "media") of the selected element's
 *     view, replacing the old per-section `SectionTabs` row entirely —
 *     there is no top menu of sections (Spec/Board/Timeline/Agents/Ops/
 *     Runs/Incident) left in the app bar or in the code (REQ-010).
 *
 * Phase 11.3a (modular shell + plugin UI package): sections/views used to be
 * a hardcoded `VIEW_SECTIONS` array (Spec/Agents/Ops, each with a fixed
 * view list). They're now whatever `shell/registry.ts` has registered —
 * the shell's own Spec section (order 10, `shell/specSection.ts`) plus
 * whatever a loaded plugin bundle added (Agents/Ops, order 20/30). `ViewMode`
 * and `ViewSection` are therefore plain `string` now rather than closed
 * unions — a plugin view id (e.g. `"pipeline"`) is exactly as valid as the
 * shell's own `"diagram"`/`"trace"`, and neither is known at OSS compile
 * time. Every function below reads the CURRENT registry snapshot
 * (`getRegisteredSections()`), so a value that isn't registered THIS
 * session (most commonly: a plugin view id persisted from a session where
 * the plugin bundle was loaded, revisited without it) falls back the same
 * way an unrecognized value always did — to the first section/its default
 * view — rather than crashing.
 */
import { getRegisteredSections } from "@/shell/registry";
import type { SectionView } from "@/shell/types";

export type ViewMode = string;
export type ViewSection = string;

export const VIEW_MODE_STORAGE_KEY = "specEditor.viewMode";

/** Every currently-registered view id, across every section. */
function allViewIds(): string[] {
  return getRegisteredSections().flatMap((s) => s.views.map((v) => v.id));
}

/** The first registered section's id — the fallback "there is no valid
 * section" default. Historically this was always `"spec"`; kept as a
 * string fallback (`"spec"`) for the pathological case of calling this
 * before the shell's own Spec section has registered itself yet. */
function firstSectionId(): ViewSection {
  return getRegisteredSections()[0]?.id ?? "spec";
}

/** Every currently-registered section id — `components/sidebar/model.ts`
 * uses this to validate a persisted sidebar tab the same way this module
 * validates a persisted view mode. */
export function getRegisteredSectionIds(): string[] {
  return getRegisteredSections().map((s) => s.id);
}

/**
 * Resolve a raw `localStorage` value into a `ViewMode`, falling back to
 * `"inbox"` only for `null`/empty storage — SCR-019: Owner Inbox is the
 * default route for a session with nothing persisted yet (the closest
 * this SPA has to a "post-login redirect", since the OSS shell itself has
 * no auth of its own).
 *
 * Fix (view-registration race, 2026-09-20 acceptance): this used to also
 * fall back to `"diagram"` for any id not YET in `allViewIds()` — which is
 * exactly what a persisted plugin view id (`"pipeline"`, `"agents"`, ...)
 * looks like on every reload, since this runs synchronously on mount,
 * long before the async `shell/pluginLoader.ts` load has resolved and the
 * plugin bundle has had a chance to register its sections. That silently
 * reset every such reload to Diagram. A raw id is now trusted and passed
 * through unchanged instead — `pages/index.tsx` shows a neutral
 * "view-pending" placeholder while `findView` doesn't have it yet, and
 * `useFindView`'s live registry subscription picks it up the instant a
 * matching view registers. Only once plugin loading has genuinely
 * finished (`shell/pluginLoader.ts`'s `pluginsState.status === "ready"`)
 * AND the view is still nowhere to be found does `pages/index.tsx` fall
 * back for real — see that file's own doc comment.
 */
export function resolveStoredViewMode(raw: string | null): ViewMode {
  if (raw) return raw;
  return "inbox";
}

/** Type guard for a raw string (e.g. a `?view=` deep-link query param) —
 * used by `routing/deeplink.ts` instead of duplicating the registry walk. */
export function isValidViewMode(raw: string | null | undefined): raw is ViewMode {
  return !!raw && allViewIds().includes(raw);
}

/** SSR-safe read of the persisted view mode; never throws. */
export function loadViewMode(): ViewMode {
  if (typeof window === "undefined") return "inbox";
  try {
    return resolveStoredViewMode(window.localStorage.getItem(VIEW_MODE_STORAGE_KEY));
  } catch {
    return "inbox";
  }
}

/** SSR-safe persist of the view mode; silently no-ops if storage is unavailable. */
// @implements COM-3076
export function saveViewMode(mode: ViewMode): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(VIEW_MODE_STORAGE_KEY, mode);
  } catch {
    // Storage may be unavailable (private browsing, VSCode webview
    // restrictions) — view mode simply won't persist across reloads.
  }
  if (typeof fetch === "function") {
    try {
      void fetch("/api/funnel/ui-view", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ view_id: mode }),
        keepalive: true,
      }).catch(() => {
        // Best-effort local journal recording; never block view switching.
      });
    } catch {
      // Ignore if fetch is unavailable or throws synchronously.
    }
  }
}

/** Which section a view mode belongs to. Falls back to the first
 * registered section for any (shouldn't-happen, or not-yet-registered)
 * mode absent from every section, so callers can use this without a
 * null-check. */
export function sectionOfView(mode: ViewMode): ViewSection {
  for (const section of getRegisteredSections()) {
    if (section.views.some((v) => v.id === mode)) return section.id;
  }
  return firstSectionId();
}

/** The default view for a section — the first view listed under it.
 * Falls back defensively if a section is ever empty/unregistered. */
export function defaultViewForSection(section: ViewSection): ViewMode {
  const found = getRegisteredSections().find((s) => s.id === section);
  return found?.views[0]?.id ?? "diagram";
}

// ──────────────────────────────────────────────────────────────────────
// "Last-used sub-view per section" — clicking a section tab (`SectionTabs`)
// re-opens whichever sub-view was last active there, not always the same
// default one.
// ──────────────────────────────────────────────────────────────────────

export const LAST_VIEW_BY_SECTION_STORAGE_KEY = "specEditor.lastViewBySection";

/** SSR-safe read of the persisted per-section last-used view map; never
 * throws, and tolerates corrupt/foreign JSON by treating it as empty. */
export function loadLastViewBySection(): Partial<Record<ViewSection, ViewMode>> {
  if (typeof window === "undefined") return {};
  try {
    const raw = window.localStorage.getItem(LAST_VIEW_BY_SECTION_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? (parsed as Partial<Record<ViewSection, ViewMode>>) : {};
  } catch {
    return {};
  }
}

/** SSR-safe persist of one section's last-used view, merged into the
 * existing map; silently no-ops if storage is unavailable. */
export function saveLastViewForSection(section: ViewSection, mode: ViewMode): void {
  if (typeof window === "undefined") return;
  try {
    const map = loadLastViewBySection();
    map[section] = mode;
    window.localStorage.setItem(LAST_VIEW_BY_SECTION_STORAGE_KEY, JSON.stringify(map));
  } catch {
    // no-op
  }
}

/** The view to land on when a section tab is clicked: its persisted
 * last-used view, if there is one and it still belongs to that section
 * (methodology/section shape could change under an old stored value),
 * else that section's default (first-listed) view. */
export function lastOrDefaultViewForSection(section: ViewSection): ViewMode {
  const found = getRegisteredSections().find((s) => s.id === section);
  const last = loadLastViewBySection()[section];
  if (last && found?.views.some((v) => v.id === last)) return last;
  return defaultViewForSection(section);
}

// ──────────────────────────────────────────────────────────────────────
// Axis helpers (COM-510) — used by `AxisMatrix`, one component covering both axes of the
// selected element's view: "time" (design-time description vs. run-time
// history) and "media" (text / image / dynamic-over-time), replacing the
// old per-section `SectionTabs` row (COM-509). Works for an element of
// any type: it reads whatever views are currently registered (across
// every section, core or plugin) and groups them by each view's own
// `timeAxis`/`mediaAxis` tag rather than by which section registered it,
// so it never needs to know about element types or section identities.
// ──────────────────────────────────────────────────────────────────────

export const TIME_AXIS_VALUES = ["design", "run"] as const;
export const MEDIA_AXIS_VALUES = ["text", "image", "dynamic"] as const;
export type TimeAxis = (typeof TIME_AXIS_VALUES)[number];
export type MediaAxis = (typeof MEDIA_AXIS_VALUES)[number];

export const TIME_AXIS_LABEL_KEYS: Record<TimeAxis, string> = {
  design: "axisTimeDesign",
  run: "axisTimeRun",
};

export const MEDIA_AXIS_LABEL_KEYS: Record<MediaAxis, string> = {
  text: "axisMediaText",
  image: "axisMediaImage",
  dynamic: "axisMediaDynamic",
};

/** @implements CON-076 — label and tooltip of media value `image` come from catalog entries, not literals. */
export const MEDIA_AXIS_TIP_KEYS: Record<MediaAxis, string> = {
  text: "axisMediaTextTip",
  image: "axisMediaImageTip",
  dynamic: "axisMediaDynamicTip",
};

export interface AxisView {
  id: string;
  timeAxis: TimeAxis;
  mediaAxis: MediaAxis;
}

function hasAxes(view: SectionView): view is SectionView & AxisView {
  return !!view.timeAxis && !!view.mediaAxis;
}

/** @implements COM-2226 — only explicit axis positions enter the catalog. */
export function allAxisViews(): AxisView[] {
  return getRegisteredSections().flatMap((s) =>
    s.views.filter(hasAxes).map((v) => ({
      id: v.id,
      timeAxis: v.timeAxis,
      mediaAxis: v.mediaAxis,
    })),
  );
}

/** @implements COM-2226 — views without both axes appear in no matrix cell. */
export function axisEligibleViews(): Array<AxisView & SectionView> {
  return getRegisteredSections()
    .filter((section) => section.id !== "inbox")
    .flatMap((section) =>
      section.views.filter((v): v is AxisView & SectionView => hasAxes(v) && v.inMenu !== false),
    );
}

/** The (defaulted) axis position of a view id — used to reflect the
 * current view onto the `?time=&media=` URL params (`views/element/
 * elementViewUrl.ts`) without that module duplicating this lookup. */
export function axisOfView(views: AxisView[], viewId: ViewMode): { timeAxis: TimeAxis; mediaAxis: MediaAxis } {
  const found = views.find((v) => v.id === viewId);
  return found ? { timeAxis: found.timeAxis, mediaAxis: found.mediaAxis } : { timeAxis: "design", mediaAxis: "text" };
}

/** The view id to switch to for a given axis combination. `pinned` is
 * whichever axis the user just clicked — it always wins over the other
 * axis when no view matches both exactly, so clicking "Run" while on a
 * media axis nothing "Run" has ends up on SOME run-time view (not stuck
 * back on the current one) instead of silently ignoring the click. */
export function viewForAxes(
  views: AxisView[],
  timeAxis: TimeAxis,
  mediaAxis: MediaAxis,
  pinned: "time" | "media",
): string | null {
  const exact = views.find((v) => v.timeAxis === timeAxis && v.mediaAxis === mediaAxis);
  if (exact) return exact.id;
  const byPinned = views.find((v) => (pinned === "time" ? v.timeAxis === timeAxis : v.mediaAxis === mediaAxis));
  if (byPinned) return byPinned.id;
  const byOther = views.find((v) => (pinned === "time" ? v.mediaAxis === mediaAxis : v.timeAxis === timeAxis));
  if (byOther) return byOther.id;
  return views[0]?.id ?? null;
}
