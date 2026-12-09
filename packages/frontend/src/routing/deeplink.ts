/**
 * Deep-link query parsing: the generic `?view=<mode>` (task 9.1) and
 * `?element=<id>` params — independent of each other, either, both, or
 * neither may be present; an empty value for either is treated as absent.
 * Pure string parsing, no DOM: takes a `location.search`-shaped string so
 * it's testable without a browser, and safe to call with an empty string
 * (no params at all).
 *
 * `src/pages/index.tsx` calls this once on mount and applies the result:
 * a non-null `viewMode` switches the view (e.g. `?view=pipeline&element=
 * IMP-1` opens the Pipeline view with that element preselected); when
 * `viewMode` is `null`, `?element=` only selects it, leaving the current
 * view mode untouched (most commonly the default "diagram" view, whose
 * only detail panel *is* the generic `ElementDetail` one).
 *
 * Fix (view-registration race, 2026-09-20 acceptance): `?view=` used to be
 * validated against the live registry (`isValidViewMode`) at parse time,
 * dropped like an absent param when unrecognized. Since this parses on
 * mount — synchronously, before the async `shell/pluginLoader.ts` load
 * has any chance to have registered a plugin bundle's sections — that
 * silently swallowed every `?view=pipeline`/`?view=agents`/... link
 * (exactly the ids a plugin bundle registers) on a fresh load. A `?view=`
 * value is now trusted and passed through unvalidated; `pages/index.tsx`
 * shows a neutral "view-pending" placeholder until a matching view
 * registers (or, if plugin loading finishes and it still never does,
 * falls back for real — see that file's own doc comment) instead of this
 * module silently deciding the link was bogus.
 */
import type { ViewMode } from "@/components/ViewSwitcher";

export interface DeepLinkParams {
  /** View mode to switch to, or `null` to leave the current one alone. */
  viewMode: ViewMode | null;
  /** Element id to select, or `null` when neither param is present. */
  elementId: string | null;
}

const NONE: DeepLinkParams = { viewMode: null, elementId: null };

/** Outcome of resolving a `?view=` value against the known view ids. */
export type ViewParamResult =
  | { kind: "absent" }
  | { kind: "known"; viewMode: ViewMode }
  | { kind: "unknown"; requested: string };

/**
 * @implements COM-224
 *
 * Resolve a raw `?view=` value into a known view id, an explicit
 * `unknown` result (so the caller can show the "unknown view" message and
 * go to the default section), or `absent`. `knownViewIds` must be read once
 * plugin loading has settled, so a plugin view id isn't misreported as unknown.
 */
export function resolveViewParam(raw: string | null | undefined, knownViewIds: readonly string[]): ViewParamResult {
  if (!raw) return { kind: "absent" };
  return knownViewIds.includes(raw) ? { kind: "known", viewMode: raw } : { kind: "unknown", requested: raw };
}

/**
 * Parse `search` (e.g. `window.location.search`, `"?view=pipeline&element=
 * IMP-1"`) into `{viewMode, elementId}`. `?view=` (an empty value treated
 * as absent; any other value is trusted as-is, not validated against the
 * registry — see this module's doc comment for why) and `?element=` are
 * independent: either, both, or neither may be present.
 */
export function parseDeepLinkParams(search: string): DeepLinkParams {
  if (!search) return NONE;
  const params = new URLSearchParams(search);

  const viewParam = params.get("view");
  const viewMode = viewParam || null;
  const elementId = params.get("element") || null;

  if (!viewMode && !elementId) return NONE;
  return { viewMode, elementId };
}
