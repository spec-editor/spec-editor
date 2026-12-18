/**
 * shell/types.ts — the typed contract every plugin UI bundle is built
 * against. No React import beyond types (`ComponentType`/`ReactNode`) —
 * this file is safe to reference from both the OSS shell and a plugin
 * bundle's own local type copy (a plugin cannot import this file at build
 * time — it's a *separate* Vite package — so its own type module
 * re-declares the same shapes structurally; see that file's own doc
 * comment).
 *
 * Phase 11.3a (modular shell + plugin UI package): the web shell ships only
 * the Spec section (Diagram, Trace Map, editing, tree, Validate/Export);
 * everything else (Agents, Ops, Observability, workers, deployments, and
 * other plugin-only capabilities) loads at runtime from a plugin's UI
 * bundle, once the MCP server's `/capabilities` reports it. This module
 * is the registry those bundles call into via `window.__specEditor.api`.
 */
import type { ComponentType, ReactNode } from "react";

// ── Views / sections (SectionTabs + SubViewTabs + main content) ────────

/** Props every registered view's main `component` receives. Kept
 * intentionally small/generic — a view that needs more (e.g. Pipeline's
 * `setViewMode` to jump elsewhere) reads it from here rather than the
 * registry growing a bespoke prop per view. */
export interface ViewComponentProps {
  /** Current host tile; shared components can change mode without remounting. */
  viewMode?: string;
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  /** Switch the whole app to a different view id — e.g. a "Report bug"
   * button jumping to Pipeline. Also settable via `setViewMode` for
   * views ported from the pre-11.3a `pages/index.tsx` that already used
   * that name. */
  setViewMode: (viewId: string) => void;
  /** The current observation window (`?window=`, e.g. `"24h"`) — COM-510.
   * A run-time view uses this to decide "no data in this window" vs. still
   * loading, and to label its `NoObservationsState` empty state. */
  window: string;
  /** Change the observation window (`?window=`) — e.g. a graph zoom. */
  setWindow?: (window: string) => void;
  /** Host container in the shell toolbar row a host-chrome view renders its header controls into. */
  toolbarHost?: HTMLElement | null;
}

export interface SectionView {
  /** Stable id, unique across every registered view (core or plugin) — reused
   * as the app's `ViewMode` value: deep links (`?view=`), persisted
   * "last used view per section", `SubViewTabs`'s tab id. */
  id: string;
  label: string;
  /** Hover tip for this view's `SubViewTabs` chip — describe the effect,
   * never restate the label (owner tooltip rule, 2026-09-20 #5). */
  tip: string;
  /** Main content, mounted in `.panel-center` while this view is active. */
  component: ComponentType<ViewComponentProps>;
  /** Extra controls in the view panel header —
   * only rendered while this view is active. Additive with anything
   * registered separately via `registerViewTools` for the same view id. */
  tools?: ComponentType<ViewComponentProps>;
  /** True when this view renders its own inspector for the selected
   * element (Trace map, Pipeline, Agents, and other views a plugin may
   * register) — the shell's generic Element Detail panel (`.panel-right`)
   * is suppressed for it, mirroring the pre-11.3a `views/inspectorPolicy.ts`.
   * Defaults to `false` (the generic panel is shown). */
  ownInspector?: boolean;
  /** Which point on the "time" axis (design-time description vs. run-time
   * history) this view shows — read by `components/ViewSwitcher.tsx`'s
   * `AxisMatrix` (COM-510) to group views by axis instead of by section.
   * Registration refuses views that omit either axis (@implements COM-2226). */
  timeAxis?: "design" | "run";
  /** Which point on the "media" axis (text / image / dynamic-over-time)
   * this view shows — same purpose as `timeAxis`, for `AxisMatrix`.
   * Registration refuses views that omit either axis. */
  mediaAxis?: "text" | "image" | "dynamic";
  /** True when the shell toolbar row offers this view a container (`ViewComponentProps.toolbarHost`). */
  hostsToolbar?: boolean;
  /** Capability flag: picking an aspect in the tree makes the aspect this
   * view's selection (the page reads this instead of the view's name). */
  followsTreeAspect?: boolean;
  /** Capability flag: with `followsTreeAspect`, the view also keeps a picked
   * `?scope=` that the page drops when the tree aspect changes. */
  resetsScopeOnAspect?: boolean;
  /** When false, the view is registered for deep-links and programmatic /
   * header-action navigation without occupying a 3-slot AxisMatrix menu cell. */
  inMenu?: boolean;
}

export interface RegisteredSection {
  id: string;
  label: string;
  /** Sort key for `SectionTabs`/render order — lower first. The shell's
   * own Spec section registers at `10`; the plugin's Agents/Ops at `20`/`30`. */
  order: number;
  views: SectionView[];
  /** Short caption shown above this section's sidebar content (the
   * pre-11.3a `Sidebar.tsx`'s static per-tab caption). */
  caption?: string;
  /** Extra buttons appended to the app bar's fixed actions row, in
   * registration order, scoped to while this section is active. Most
   * global actions (e.g. a plugin's own header action, shown in every
   * section) should use the standalone `registerHeaderAction` instead. */
  headerActions?: HeaderActionComponent[];
}

// ── Header actions (global, section-independent) ───────────────────────

/** A component with no meaningful props of its own (it reads everything
 * it needs from `shell.hooks.useSelection()`/`useMcp()` etc. itself — see
 * `shell/selection.ts`'s doc comment for why). Typed as an empty object
 * rather than `Record<string, never>`: an explicit string index signature
 * there trips a TypeScript JSX-attributes quirk over the `key` prop when
 * mapping an array of these with `.map((C, i) => <C key={i} />)`. */
// eslint-disable-next-line @typescript-eslint/ban-types
export type HeaderActionComponent = ComponentType<{}>;

/** A core-known place a header action fills. `report-bug`: the action that
 * reports a bug, replaced by «Update available» while a newer version is known. */
export interface HeaderActionOptions {
  slot?: "report-bug";
}

// ── Element Detail extra sections ───────────────────────────────────────

export interface DetailSectionProps {
  elementId: string;
  onNavigate?: (id: string) => void;
}

export interface RegisteredDetailSection {
  id: string;
  /** Sort key — lower first. Omit for "append after everything else". */
  order?: number;
  /** The element card's named section this one renders inside (CON-093);
   * omitted, Delivery. A plugin section is never a block of its own. */
  section?: "acceptance" | "delivery";
  component: ComponentType<DetailSectionProps>;
}

// ── Diagram overlays (Trace Map: Swarm / Changes / other plugin overlays) ─

/** A generic per-node visual marker a diagram overlay contributes — the
 * shell's `GraphCanvas`/`GraphNodeCard` know how to *render* one of these,
 * but nothing about what a "swarm" or "change" is; that semantic mapping
 * lives entirely in the plugin overlay module that produces it. */
export interface OverlayVisual {
  /** Ring color around the node card. When more than one active overlay
   * sets this for the same node, the last-registered overlay wins (same
   * precedence the pre-11.3a code gave "changes" over "swarm"). */
  ringColor?: string;
  ringDashed?: boolean;
  /** Small corner badge text, e.g. "🐞 3". Additive across overlays —
   * unlike `ringColor`, only ever set by one overlay in practice, but the
   * last-set one wins if more than one supplies it. */
  badge?: string;
  badgeTip?: string;
  /** Small label line under the node's title, colored like `ringColor`. */
  label?: string;
  /** The registered overlay (`DiagramOverlay.id`) that most recently set a
   * field on this visual — `shell/diagramOverlays.tsx`'s merge tags it in,
   * callers never need to set it themselves. `GraphCanvas` reflects it
   * back as `graph-node-card--{sourceId}` (a generic string interpolation
   * — the canvas has no built-in knowledge of what "changes"/"swarm"/ or
   * any other overlay id means) so overlay-specific styling/tests can
   * still target a node THIS overlay decorated, the same
   * `.graph-node-card--changes`/`--swarm` markers `globals.css` already
   * documents. Same
   * last-registered-overlay-wins precedent as `ringColor` above when more
   * than one active overlay touches the same node. */
  sourceId?: string;
}

/** Import-free structural shape of `graph/types.ts`'s `GraphModel` — kept
 * local so this module doesn't force every consumer to also import the
 * full graph type module; both shapes are the same at the JSON boundary.
 * Deliberately no index signature: TypeScript only treats a named
 * interface (e.g. `GraphNodeData`) as assignable to an indexed type when
 * it *also* declares a matching index signature, so `{[k:string]:unknown}`
 * here would reject the real `GraphModel` structurally despite every
 * field being compatible — see the call site in `views/TraceMapView.tsx`. */
export interface DiagramOverlayGraphModel {
  nodes: Array<{ id: string }>;
  edges: Array<{ id: string; source: string; target: string }>;
}

export interface DiagramOverlayProps {
  model: DiagramOverlayGraphModel;
  selectedId: string | null;
  onSelect: (id: string) => void;
}

export interface DiagramOverlayResult {
  /** Per-node visuals to merge into the Trace Map's `GraphCanvas`. Return
   * `undefined` (or an empty map) while inactive/loading/no data. */
  visuals?: Map<string, OverlayVisual>;
  /** Rendered in the Trace Map's overlay toolbar row (this overlay's own
   * toggle button + any extra controls, e.g. Changes' run picker). */
  toolbar?: ReactNode;
  /** Rendered in the Trace Map's inspector column, above the generic
   * `GraphInspector` (e.g. the selected node's delta card, or other
   * overlay-specific detail for it). */
  inspector?: ReactNode;
}

export interface DiagramOverlay {
  /** Unique id — also used as the React key for this overlay's runner. */
  id: string;
  /**
   * A real React hook: called unconditionally, once per render, by the
   * shell's `OverlayRunner` for this overlay only (never in a loop over a
   * variable-length array) — implementations may freely use
   * `useState`/`useEffect`/etc.
   *
   * IMPORTANT: the shell reports this hook's return value to
   * `useDiagramOverlays` via an effect keyed on that return value's
   * *identity* (`shell/diagramOverlays.tsx`'s `OverlayRunner`) — same as
   * any hook whose result feeds a `useEffect` dependency array elsewhere.
   * Returning a fresh `{visuals, toolbar, inspector}` object (and a fresh
   * `Map`/`ReactNode` inside it) on every render when nothing actually
   * changed will re-fire that effect every render and never converge.
   * Wrap the returned object (and any `Map` inside it) in `useMemo`,
   * keyed on the real inputs that decide it (e.g. `[enabled, data]`), the
   * same way `views/TraceMapView.tsx` memoized this exact computation
   * before phase 11.3a moved it into a plugin.
   */
  useDiagramOverlay: (props: DiagramOverlayProps) => DiagramOverlayResult;
}

// ── View tools (cross-boundary addition to an existing view) ───────────

/** Extra view panel header content for an EXISTING view id (OSS or the plugin),
 * additive to that view's own static `tools` — the mechanism a plugin uses to
 * put "⟲ Reengineer from code…" on the shell-owned Diagram/Trace views
 * without the shell knowing a plugin exists. Rendered after the view's own
 * `tools`, in registration order. */
export interface ViewToolsRegistration {
  viewId: string;
  component: ComponentType<ViewComponentProps>;
}

/** A tab a plugin adds INSIDE an existing view (e.g. Benchmark inside
 * Delivery): never a view of its own, so it is in no axis cell and no
 * `?view=` id. The host view renders its tabs after its own content tab. */
export interface RegisteredViewTab {
  viewId: string;
  id: string;
  label: string;
  /** Hover tip of the tab — describe the effect, never restate the label. */
  tip: string;
  component: ComponentType<ViewComponentProps>;
}

// ── Graph profiles / node renderers ─────────────────────────────────────

/** @implements COM-1094 — a declarative aspect ↔ graph profile. */
export interface GraphProfile {
  /** Unique id; a second registration with the same id is rejected. */
  id: string;
  /** Aspect this profile browses. */
  aspect: string;
  label: string;
  /** Key of a registered node renderer used to draw this profile's nodes. */
  nodeRenderer?: string;
}

/** @implements COM-1095 — component the canvas renders a node with. */
export type NodeRendererComponent = (props: Record<string, unknown>) => ReactNode;
