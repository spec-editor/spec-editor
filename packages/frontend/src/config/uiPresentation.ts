/**
 * uiPresentation — the typed reader for `ui-presentation.json`, the single
 * declarative source of the web UI's presentation decisions.
 *
 * @implements REQ-055 — one interface language for every section: the
 * language and every shared label live in the config file, so a view never
 * hard-codes a caption in a second language. `uiText` is the only way a view
 * gets a label; adding one means adding it to the config, in the declared
 * language.
 * @implements REQ-072 — the interface language is English and every
 * user-visible string of the web UI is an entry of this catalog;
 * `scripts/check-no-cyrillic-ui.mjs` fails CI on a Cyrillic literal in UI
 * source.
 * @implements CON-020 — the loading-state limit (`loading.timeoutMs`,
 * 10 seconds by default) that `components/ui.tsx`'s `LoadingState` counts
 * down, after which it must show data, empty or a timeout error with retry.
 * @implements REQ-056 — the legend definitions for the three graphical
 * views (Timeline, Trace map, org graph): what every colour, node shape and
 * edge type means. `legendEntries` returns only the entries whose key occurs
 * in the currently displayed data set, so a legend recomputes with filters.
 * @implements WID-077 — the Trace map's start budget: neighbourhood depth
 * around the selected element, the default slice size used with no
 * selection, the reversible expansion steps and the minimum fit zoom that
 * keeps node labels from overlapping.
 *
 * Kept as a JSON file (not a TS constant) so the presentation decisions
 * read as data an owner can review in one place, and so `data/`-style
 * declarative review applies to them; `resolveColor` is the only piece of
 * interpretation, mapping a `colorToken` onto `styles/theme.ts` instead of
 * duplicating hex values in the config.
 */
import config from "./ui-presentation.json";
import { colors } from "@/styles/theme";

export type LegendView = "traceMap" | "timeline" | "orgGraph";

/** How a legend entry draws its sample: a filled swatch (colour meaning), a
 * solid/dashed line (edge-type meaning), or a node card (shape meaning). */
export type LegendMark = "swatch" | "line" | "dashed" | "node" | "node-bug" | "cluster";

export interface LegendEntry {
  /** Key a view reports as "present in the current data set". */
  key: string;
  mark: LegendMark;
  /** CSS colour, already resolved from `colorToken`/`color`. */
  color: string;
  label: string;
}

export interface TraceMapBudget {
  /** Hops around the selected element shown on open. */
  neighbourhoodDepth: number;
  /** Node budget of the default slice shown when nothing is selected. */
  defaultSliceSize: number;
  /** Lower bound for the fit-on-open zoom — below this, node labels start to
   * overlap, so the start budget is sized to be readable at this zoom. */
  minFitZoom: number;
  /** Expansion steps offered, in order; each one is reversible. */
  expansionSteps: readonly TraceMapExpansionStep[];
}

export type TraceMapExpansionStep = "neighbours" | "aspect" | "graph";

interface RawLegendEntry {
  key: string;
  mark: string;
  color?: string;
  colorToken?: string;
  label: string;
}

/** The one interface language every section's labels are written in. */
export const INTERFACE_LANGUAGE: string = config.language;

/** The limit a loading indicator may not outlive (CON-020). */
export const LOADING_TIMEOUT_MS: number = config.loading.timeoutMs;

export const TRACE_MAP_BUDGET: TraceMapBudget = {
  neighbourhoodDepth: config.traceMap.neighbourhoodDepth,
  defaultSliceSize: config.traceMap.defaultSliceSize,
  minFitZoom: config.traceMap.minFitZoom,
  expansionSteps: config.traceMap.expansionSteps as readonly TraceMapExpansionStep[],
};

const STRINGS: Record<string, string> = config.strings;

/**
 * The label for `key`, in the interface language, with `{placeholder}`s
 * replaced by `vars`. An unknown key returns the key itself — visible in the
 * UI as an obviously missing label rather than as a caption silently
 * falling back to another language.
 */
export function uiText(key: string, vars?: Record<string, string | number>): string {
  const template = STRINGS[key] ?? key;
  if (!vars) return template;
  return template.replace(/\{(\w+)\}/g, (match, name: string) =>
    name in vars ? String(vars[name]) : match,
  );
}

/** Resolves `accent.error`-style token paths against `styles/theme.ts`. */
function resolveColor(entry: RawLegendEntry): string {
  if (entry.color) return entry.color;
  const [group, name] = (entry.colorToken ?? "").split(".");
  const palette = (colors as unknown as Record<string, Record<string, string>>)[group];
  return palette?.[name] ?? colors.border.default;
}

function rawEntries(view: LegendView): RawLegendEntry[] {
  return config.legends[view].entries as RawLegendEntry[];
}

/**
 * The legend of `view`, narrowed to the notations that actually occur in the
 * data currently on screen (REQ-056). Config order is preserved, so a
 * legend's reading order is a presentation decision, not an artifact of the
 * order nodes happened to arrive in.
 */
export function legendEntries(
  view: LegendView,
  activeKeys: Iterable<string>,
): LegendEntry[] {
  const active = activeKeys instanceof Set ? activeKeys : new Set(activeKeys);
  return rawEntries(view)
    .filter((entry) => active.has(entry.key))
    .map((entry) => ({
      key: entry.key,
      mark: entry.mark as LegendMark,
      color: resolveColor(entry),
      label: entry.label,
    }));
}

/** Every key `view`'s legend can explain — used by tests and by views that
 * need to check a key they compute is actually described somewhere. */
export function legendKeys(view: LegendView): string[] {
  return rawEntries(view).map((entry) => entry.key);
}
