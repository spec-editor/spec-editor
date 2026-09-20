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
 */
import { useSyncExternalStore } from "react";
import { noteRegistration } from "./slotValidation";
import type {
  DetailSectionProps,
  DiagramOverlay,
  HeaderActionComponent,
  RegisteredDetailSection,
  RegisteredSection,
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
 * refreshes in dev. */
export function registerSection(section: RegisteredSection): void {
  noteRegistration("section", section.id);
  const current = sectionsStore.get();
  const idx = current.findIndex((s) => s.id === section.id);
  const next = idx === -1 ? [...current, section] : current.map((s, i) => (i === idx ? section : s));
  sectionsStore.set([...next].sort((a, b) => a.order - b.order));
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
 * uses this so a Pro section's own sidebar tree appears the moment that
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

export function registerHeaderAction(component: HeaderActionComponent): void {
  const current = headerActionsStore.get();
  if (current.includes(component)) return;
  headerActionsStore.set([...current, component]);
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

export function useRegisteredDiagramOverlays(): DiagramOverlay[] {
  return useSyncExternalStore(diagramOverlaysStore.subscribe, diagramOverlaysStore.get, diagramOverlaysStore.get);
}
