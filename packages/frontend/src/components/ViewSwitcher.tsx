"use client";

/**
 * ViewSwitcher — the app's two-row navigation model (UX audit fix,
 * 2026-09-20: "the same buttons move to different places while you
 * navigate to different modes — this is an antipattern", Nielsen H4).
 * Split into two fixed-position components, never both variable-content
 * chip rows:
 *
 *   - `SectionTabs` — the PRIMARY navigation (`.appbar`, row 1).
 *   - `SubViewTabs` — the LOCAL navigation (`.viewbar`, row 2): the active
 *     section's own sub-views, also always in the same place (row 2,
 *     left) — only the *set* of tabs changes with the section, never
 *     their row/slot.
 *
 * Phase 11.3a (modular shell + Pro UI package): sections/views used to be
 * a hardcoded `VIEW_SECTIONS` array (Spec/Agents/Ops, each with a fixed
 * view list). They're now whatever `shell/registry.ts` has registered —
 * the shell's own Spec section (order 10, `shell/specSection.ts`) plus
 * whatever a loaded Pro bundle added (Agents/Ops, order 20/30). `ViewMode`
 * and `ViewSection` are therefore plain `string` now rather than closed
 * unions — a Pro view id (e.g. `"pipeline"`) is exactly as valid as the
 * shell's own `"diagram"`/`"trace"`, and neither is known at OSS compile
 * time. Every function below reads the CURRENT registry snapshot
 * (`getRegisteredSections()`), so a value that isn't registered THIS
 * session (most commonly: a Pro view id persisted from a session where
 * the Pro bundle was loaded, revisited without it) falls back the same
 * way an unrecognized value always did — to the first section/its default
 * view — rather than crashing.
 */
import { getRegisteredSections, useRegisteredSections as useRegisteredSectionsLive } from "@/shell/registry";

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
 * Resolve a raw `localStorage` value into a `ViewMode`, migrating the old
 * pre-ViewSwitcher value `"graph"` to `"trace"`, and falling back to
 * `"diagram"` only for `null`/empty storage.
 *
 * Fix (view-registration race, 2026-09-20 acceptance): this used to also
 * fall back to `"diagram"` for any id not YET in `allViewIds()` — which is
 * exactly what a persisted Pro view id (`"pipeline"`, `"agents"`, ...)
 * looks like on every reload, since this runs synchronously on mount,
 * long before the async `shell/pluginLoader.ts` load has resolved and the
 * Pro bundle has had a chance to register its sections. That silently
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
  if (raw === "graph") return "trace";
  if (raw) return raw;
  return "diagram";
}

/** Type guard for a raw string (e.g. a `?view=` deep-link query param) —
 * used by `routing/deeplink.ts` instead of duplicating the registry walk. */
export function isValidViewMode(raw: string | null | undefined): raw is ViewMode {
  return !!raw && allViewIds().includes(raw);
}

/** SSR-safe read of the persisted view mode; never throws. */
export function loadViewMode(): ViewMode {
  if (typeof window === "undefined") return "diagram";
  try {
    return resolveStoredViewMode(window.localStorage.getItem(VIEW_MODE_STORAGE_KEY));
  } catch {
    return "diagram";
  }
}

/** SSR-safe persist of the view mode; silently no-ops if storage is unavailable. */
export function saveViewMode(mode: ViewMode): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(VIEW_MODE_STORAGE_KEY, mode);
  } catch {
    // Storage may be unavailable (private browsing, VSCode webview
    // restrictions) — view mode simply won't persist across reloads.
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
// SectionTabs — row 1 (`.appbar`) primary navigation.
// ──────────────────────────────────────────────────────────────────────

export interface SectionTabsProps {
  value: ViewSection;
  onChange: (section: ViewSection) => void;
  className?: string;
}

/** The registered-sections tab strip in the app bar's left slot. Stays in
 * the exact same place across every view (UX audit fix). Reads the live
 * registry via `useRegisteredSections()` (not the plain getter) so a Pro
 * bundle's sections appear the moment it finishes loading, with no reload. */
export function SectionTabs({ value, onChange, className }: SectionTabsProps) {
  const sections = useRegisteredSectionsLive();
  return (
    <div
      className={`section-tabs ${className || ""}`}
      role="tablist"
      data-testid="section-tabs"
      data-spec-id="WID-013"
    >
      {sections.map((section) => (
        <button
          key={section.id}
          type="button"
          role="tab"
          aria-selected={value === section.id}
          className={`section-tab ${value === section.id ? "active" : ""}`}
          onClick={() => onChange(section.id)}
          data-testid={`section-tab-${section.id}`}
          data-tip={section.caption}
        >
          {section.label}
        </button>
      ))}
    </div>
  );
}

// ──────────────────────────────────────────────────────────────────────
// SubViewTabs — row 2 (`.viewbar`) local navigation: the active
// section's own sub-views only.
// ──────────────────────────────────────────────────────────────────────

export interface SubViewTabsProps {
  section: ViewSection;
  value: ViewMode;
  onChange: (mode: ViewMode) => void;
  className?: string;
}

/** The active section's sub-view tabs, always rendered row 2/left. Keeps
 * `data-spec-id="WID-012"` (S18/tests target the breakpoint SDK's capture
 * target here). */
export function SubViewTabs({ section, value, onChange, className }: SubViewTabsProps) {
  const sections = useRegisteredSectionsLive();
  const views = sections.find((s) => s.id === section)?.views ?? [];
  return (
    <div
      className={`subview-tabs ${className || ""}`}
      role="tablist"
      data-testid="subview-tabs"
      data-spec-id="WID-012"
    >
      {views.map((v) => (
        <button
          key={v.id}
          type="button"
          role="tab"
          aria-selected={value === v.id}
          className={`chip chip-type ${value === v.id ? "active" : ""}`}
          onClick={() => onChange(v.id)}
          data-testid={`subview-tab-${v.id}`}
          data-tip={v.tip}
        >
          {v.label}
        </button>
      ))}
    </div>
  );
}
