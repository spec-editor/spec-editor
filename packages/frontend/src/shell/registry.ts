"use client";

/**
 * shell/registry.ts — the mutable store behind `window.__specEditor.api`.
 * A plugin bundle's `register(shell)` entry point calls these (indirectly,
 * through the `shell` object `bootstrap.ts` hands it) some time AFTER the
 * OSS shell has already rendered once — `useRegisteredSections()` and
 * friends below subscribe via `useSyncExternalStore` so the app re-renders
 * the moment a section/action/overlay/detail-section is registered, no
 * page reload required.
 *
 * Kept framework-thin: registration functions are plain synchronous
 * pushes into module-level arrays (idempotent by id — a plugin bundle that
 * somehow loads twice in one session, e.g. a hot module reload during
 * dev, doesn't duplicate its own sections). No plugin ever needs to
 * "unregister" — the process lifetime of a page load is short enough that
 * this hasn't been worth building.
 *
 * @implements COM-669 — `registerSection` registers each view id once: the
 * first owner keeps it, a same-component repeat is a no-op, a conflicting
 * one logs one console error; `getRegisteredViewIds` lists the ids.
 */
import { useMemo, useSyncExternalStore } from "react";
import { noteRegistration } from "./slotValidation";
import type {
  DetailSectionProps,
  DiagramOverlay,
  GraphProfile,
  NodeRendererComponent,
  HeaderActionComponent,
  HeaderActionOptions,
  RegisteredDetailSection,
  RegisteredSection,
  RegisteredViewTab,
  SectionView,
  ViewToolsRegistration,
} from "./types";

// ── Generic tiny store helper ────────────────────────────────────────────

type Listener = () => void;

function createStore<T>(initial: T) {
  let state = initial;
  const listeners = new Set<Listener>();
  return {
    get: () => state,
    set: (next: T) => {
      state = next;
      for (const l of listeners) l();
    },
    subscribe: (l: Listener) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
  };
}

// ── Sections ─────────────────────────────────────────────────────────────

const sectionsStore = createStore<RegisteredSection[]>([]);

/** Register a section (Spec, Agents, Ops, ...). Calling this again with an
 * id that's already registered replaces that section in place (keeps its
 * original position) rather than adding a duplicate — mainly so the
 * shell's own `registerSpecSection` call can be idempotent across fast
 * refreshes in dev.
 * @implements COM-2226 — section registration also refuses views missing either axis.
 */
export function registerSection(section: RegisteredSection): void {
  noteRegistration("section", section.id);
  // A view id is registered exactly once: the first owner keeps it. The same
  // component again is a no-op; a different one is rejected with one console
  // error (never a toast).
  const current = sectionsStore.get();
  const kept: SectionView[] = [];
  const views = section.views.filter((v) => {
    if (refuseAxislessView(v.id, v)) return false;
    const owner = current.find((s) => s.id !== section.id && s.views.some((o) => o.id === v.id));
    if (!owner) {
      const others = current.filter((s) => s.id !== section.id).flatMap((s) => s.views);
      if (refuseUnreachableView(v.id, v, [...others, ...kept])) return false;
      kept.push(v);
      return true;
    }
    if (owner.views.find((o) => o.id === v.id)?.component !== v.component) {
      console.error(
        `View id "${v.id}" is already registered by section "${owner.id}"; rejected the registration from section "${section.id}"`,
      );
    }
    return false;
  });
  section = { ...section, views };
  const idx = current.findIndex((s) => s.id === section.id);
  const next = idx === -1 ? [...current, section] : current.map((s, i) => (i === idx ? section : s));
  sectionsStore.set([...next].sort((a, b) => a.order - b.order));
}

/**
 * @implements COM-2226 — `refuse_axisless_view(view_id, axes)`: a view registered without both a
 * time axis and a media axis is refused with a message naming the view; it never lands in
 * Design × Text by default and appears in no axis cell. Returns true when refused.
 */
export function refuseAxislessView(viewId: string, axes: { timeAxis?: string; mediaAxis?: string }): boolean {
  if (axes.timeAxis && axes.mediaAxis) return false;
  const missing = [!axes.timeAxis && "time", !axes.mediaAxis && "media"].filter(Boolean).join(" and ");
  console.error(`registerView: view "${viewId}" has no ${missing} axis; rejected the registration`);
  return true;
}

/** Views the menu shows per (time, media) cell: the view column of the axis matrix. */
export const MENU_VIEW_CAPACITY = 3;

/**
 * @implements COM-2229 — `refuse_unreachable_view(view_id, cell)`: a registration that would put
 * more views in one cell than the menu shows is refused with a message naming the view; the view
 * is placed in no cell. Returns true when refused.
 */
export function refuseUnreachableView(
  viewId: string,
  cell: { timeAxis?: string; mediaAxis?: string; inMenu?: boolean },
  registered: readonly { id: string; timeAxis?: string; mediaAxis?: string; inMenu?: boolean }[],
): boolean {
  if (cell.inMenu === false) return false;
  const inCell = registered.filter(
    (v) =>
      v.inMenu !== false &&
      v.id !== viewId &&
      v.timeAxis === cell.timeAxis &&
      v.mediaAxis === cell.mediaAxis,
  );
  if (inCell.length < MENU_VIEW_CAPACITY) return false;
  console.error(
    `registerView: view "${viewId}" exceeds the ${MENU_VIEW_CAPACITY} views the menu shows for ` +
      `${cell.timeAxis} × ${cell.mediaAxis}; rejected the registration`,
  );
  return true;
}

/**
 * @implements COM-1530 — `register_atlas_view`: the host routes the Atlas plugin through
 * this registry; the host registers Traces and Model for design × image.
 * @implements COM-1507 — `register_view_in_section`: add `view` to an existing
 * section; the views named in `replace` leave it in the same store update, so
 * no state holds both. An unknown section or an already registered view id is
 * rejected with a console error (COM-669 rule unchanged).
 * @implements COM-2229 — count only replacements removed from the target section when checking capacity.
 */
export function registerView(args: { sectionId: string; view: SectionView; replace?: string[] }): void {
  const { sectionId, view, replace = [] } = args;
  if (refuseAxislessView(view.id, view)) return;
  const current = sectionsStore.get();
  const section = current.find((s) => s.id === sectionId);
  if (!section) {
    console.error(`registerView: section "${sectionId}" is not registered; rejected view "${view.id}"`);
    return;
  }
  const taken = current.flatMap((s) => s.views).find((v) => v.id === view.id);
  if (taken) {
    if (taken.component !== view.component) {
      console.error(`View id "${view.id}" is already registered; rejected the registration`);
    }
    return;
  }
  const remaining = current.flatMap((s) => s.views.filter((v) => s.id !== sectionId || !replace.includes(v.id)));
  if (refuseUnreachableView(view.id, view, remaining)) return;
  const views = [...section.views.filter((v) => !replace.includes(v.id)), view];
  for (const id of section.views.map((v) => v.id).filter((id) => replace.includes(id))) replacedViews.set(id, view.id);
  sectionsStore.set(current.map((s) => (s.id === sectionId ? { ...s, views } : s)));
}

/** Replaced view id -> the id of the view that replaced it (`registerView`'s `replace`). */
const replacedViews = new Map<string, string>();

/** @implements COM-1530 — a view replaced by `registerView`
 * opens the view that replaced it; any other id is returned unchanged. */
export function replacementOfView(id: string): string {
  let current = id;
  for (let next = replacedViews.get(current); next && next !== id; next = replacedViews.get(current)) current = next;
  return current;
}

/** Read-only list of every registered view id, for tests. */
export function getRegisteredViewIds(): readonly string[] {
  return getAllViews().map((v) => v.view.id);
}

export function getRegisteredSections(): RegisteredSection[] {
  return sectionsStore.get();
}

export function useRegisteredSections(): RegisteredSection[] {
  return useSyncExternalStore(sectionsStore.subscribe, sectionsStore.get, sectionsStore.get);
}

/** Every registered view across every section, in section order then view
 * order — the flat lookup `sectionOfView`/`viewHasOwnInspector`/deep-link
 * resolution need. */
export function getAllViews(): Array<{ section: RegisteredSection; view: SectionView }> {
  const out: Array<{ section: RegisteredSection; view: SectionView }> = [];
  for (const section of getRegisteredSections()) {
    for (const view of section.views) out.push({ section, view });
  }
  return out;
}

export function findView(viewId: string): { section: RegisteredSection; view: SectionView } | null {
  return getAllViews().find((v) => v.view.id === viewId) ?? null;
}

/** Reactive counterpart of `findView` — re-renders the caller when a
 * plugin bundle registers/replaces a section after the fact (`Sidebar`
 * uses this so a plugin section's own sidebar tree appears the moment that
 * bundle finishes loading, no reload needed). */
export function useFindView(viewId: string): { section: RegisteredSection; view: SectionView } | null {
  const sections = useRegisteredSections();
  for (const section of sections) {
    const view = section.views.find((v) => v.id === viewId);
    if (view) return { section, view };
  }
  return null;
}

// ── Header actions (global) ─────────────────────────────────────────────

const headerActionsStore = createStore<HeaderActionComponent[]>([]);

const reportBugActions = new Set<HeaderActionComponent>();

/** @implements WID-027 -- `slot: "report-bug"` names the action whose place the update button takes. */
export function registerHeaderAction(component: HeaderActionComponent, options?: HeaderActionOptions): void {
  if (options?.slot === "report-bug") reportBugActions.add(component);
  const current = headerActionsStore.get();
  if (current.includes(component)) return;
  headerActionsStore.set([...current, component]);
}

export function isReportBugAction(component: HeaderActionComponent): boolean {
  return reportBugActions.has(component);
}

export function useHeaderActions(): HeaderActionComponent[] {
  return useSyncExternalStore(headerActionsStore.subscribe, headerActionsStore.get, headerActionsStore.get);
}

// ── View tools (cross-boundary addition to an existing view) ───────────

const viewToolsStore = createStore<ViewToolsRegistration[]>([]);

export function registerViewTools(viewId: string, component: ViewToolsRegistration["component"]): void {
  noteRegistration("viewTools", viewId);
  const current = viewToolsStore.get();
  if (current.some((r) => r.viewId === viewId && r.component === component)) return;
  viewToolsStore.set([...current, { viewId, component }]);
}

export function useViewTools(viewId: string): ViewToolsRegistration["component"][] {
  const all = useSyncExternalStore(viewToolsStore.subscribe, viewToolsStore.get, viewToolsStore.get);
  return all.filter((r) => r.viewId === viewId).map((r) => r.component);
}

// ── View tabs (a tab inside an existing view, not a view of its own) ───

const viewTabsStore = createStore<RegisteredViewTab[]>([]);

/** @implements COM-2118 — a plugin tab inside a host view (Benchmark inside Delivery); idempotent by view and tab id. */
export function registerViewTab(tab: RegisteredViewTab): void {
  const current = viewTabsStore.get();
  const idx = current.findIndex((t) => t.viewId === tab.viewId && t.id === tab.id);
  viewTabsStore.set(idx === -1 ? [...current, tab] : current.map((t, i) => (i === idx ? tab : t)));
}

export function useViewTabs(viewId: string): RegisteredViewTab[] {
  const all = useSyncExternalStore(viewTabsStore.subscribe, viewTabsStore.get, viewTabsStore.get);
  return useMemo(() => all.filter((t) => t.viewId === viewId), [all, viewId]);
}

// ── Element Detail extra sections ───────────────────────────────────────

const detailSectionsStore = createStore<RegisteredDetailSection[]>([]);

export function registerDetailSection(section: RegisteredDetailSection): void {
  noteRegistration("detailSection", section.id);
  const current = detailSectionsStore.get();
  const idx = current.findIndex((s) => s.id === section.id);
  const next = idx === -1 ? [...current, section] : current.map((s, i) => (i === idx ? section : s));
  detailSectionsStore.set([...next].sort((a, b) => (a.order ?? 100) - (b.order ?? 100)));
}

export function useDetailSections(): RegisteredDetailSection[] {
  return useSyncExternalStore(detailSectionsStore.subscribe, detailSectionsStore.get, detailSectionsStore.get);
}

export type { DetailSectionProps };

// ── Diagram overlays ────────────────────────────────────────────────────

const diagramOverlaysStore = createStore<DiagramOverlay[]>([]);

export function registerDiagramOverlay(overlay: DiagramOverlay): void {
  noteRegistration("diagramOverlay", overlay.id);
  const current = diagramOverlaysStore.get();
  if (current.some((o) => o.id === overlay.id)) return;
  diagramOverlaysStore.set([...current, overlay]);
}

/** @implements REQ-164 — the overlays registered so far, handed to the atlas bridge as its `overlays` layers. */
export function getRegisteredDiagramOverlays(): DiagramOverlay[] {
  return diagramOverlaysStore.get();
}

export function useRegisteredDiagramOverlays(): DiagramOverlay[] {
  return useSyncExternalStore(diagramOverlaysStore.subscribe, diagramOverlaysStore.get, diagramOverlaysStore.get);
}

// ── Graph profiles ──────────────────────────────────────────────────────

const graphProfilesStore = createStore<GraphProfile[]>([]);

/**
 * @implements COM-1094 — `register_graph_profile`: a profile whose id is
 * already registered is rejected with a console error (same rule as
 * `registerSection`); the same object again is a silent no-op.
 */
export function registerGraphProfile(profile: GraphProfile): void {
  const current = graphProfilesStore.get();
  const existing = current.find((p) => p.id === profile.id);
  if (existing) {
    if (existing !== profile) {
      console.error(`Graph profile id "${profile.id}" is already registered; rejected the duplicate registration`);
    }
    return;
  }
  graphProfilesStore.set([...current, profile]);
}

/** @implements COM-1223 — register_type_profile: the profiles registered so far, plugin-added ones included. */
export function getRegisteredGraphProfiles(): GraphProfile[] {
  return graphProfilesStore.get();
}

/** @implements COM-1223 — register_type_profile: the registered profiles, re-read when a plugin adds one. */
export function useRegisteredGraphProfiles(): GraphProfile[] {
  return useSyncExternalStore(graphProfilesStore.subscribe, graphProfilesStore.get, graphProfilesStore.get);
}

/**
 * @implements COM-1094 — `resolve_graph_profiles`: for each aspect the
 * plugin registry wins over the methodology `visual` hint, which wins over
 * the derived default.
 */
export function resolveGraphProfiles(
  registered: readonly GraphProfile[],
  visualHints: readonly GraphProfile[],
  derivedDefaults: readonly GraphProfile[],
): GraphProfile[] {
  const byAspect = new Map<string, GraphProfile[]>();
  for (const layer of [derivedDefaults, visualHints]) {
    for (const p of layer) byAspect.set(p.aspect, [p]);
  }
  const pluginAspects = new Set<string>();
  for (const p of registered) {
    if (!pluginAspects.has(p.aspect)) byAspect.set(p.aspect, []);
    pluginAspects.add(p.aspect);
    byAspect.get(p.aspect)!.push(p);
  }
  return [...byAspect.values()].flat();
}

/** @implements COM-1094 — the `useGraphProfiles()` hook. */
export function useGraphProfiles(
  visualHints: readonly GraphProfile[] = [],
  derivedDefaults: readonly GraphProfile[] = [],
): GraphProfile[] {
  const registered = useSyncExternalStore(graphProfilesStore.subscribe, graphProfilesStore.get, graphProfilesStore.get);
  return resolveGraphProfiles(registered, visualHints, derivedDefaults);
}

// ── Node renderers ──────────────────────────────────────────────────────

const nodeRenderersStore = createStore<Record<string, NodeRendererComponent>>({});

/** @implements COM-1095 — a key is registered once; a conflicting one is rejected with a console error. */
export function registerNodeRenderer(key: string, component: NodeRendererComponent): void {
  const current = nodeRenderersStore.get();
  if (key in current) {
    if (current[key] !== component) {
      console.error(`Node renderer key "${key}" is already registered; rejected the duplicate registration`);
    }
    return;
  }
  nodeRenderersStore.set({ ...current, [key]: component });
}

export function useNodeRenderers(): Record<string, NodeRendererComponent> {
  return useSyncExternalStore(nodeRenderersStore.subscribe, nodeRenderersStore.get, nodeRenderersStore.get);
}
