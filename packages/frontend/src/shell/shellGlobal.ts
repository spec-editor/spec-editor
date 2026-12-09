"use client";

/**
 * shell/shellGlobal.ts — builds `window.__specEditor`, the object every
 * plugin UI bundle's `register(shell)` receives (and that a plugin's own Vite
 * build's `react`/`react-dom`/`react/jsx-runtime` aliases read `React`/
 * `ReactDOM`/`jsxRuntime` from at module-evaluation time — see that
 * bundle's own Vite config). Installed once, synchronously, from
 * `pages/_app.tsx` at module scope — i.e. before `shell/pluginLoader.ts`'s
 * `loadPlugins()` (always async: it starts with a `fetch`) can possibly
 * resolve, satisfying the "exposed BEFORE plugin bundles load" contract.
 */
import * as React from "react";
import * as ReactDOM from "react-dom";
import * as JsxRuntime from "react/jsx-runtime";
import { useMcp } from "@/mcp/McpContext";
import { useSseEvents } from "@/mcp/useSseEvents";
import { useSelection } from "./selection";
import { getMcpBaseUrl, getMcpUrl } from "@/mcp/McpClient";
import {
  fetchElementList,
  fetchElementTree,
  invalidateElementList,
  reloadElementList,
  reloadElementTree,
} from "@/mcp/elementList";
import { LoadingState, ErrorBanner, EmptyState } from "@/components/ui";
import { ConfirmDialog } from "@/components/edit/ConfirmDialog";
import { SearchPicker } from "@/components/edit/SearchPicker";
import { AccessibleModal } from "@/components/ui/AccessibleModal";
import { TOOLTIP_ATTR, TOOLTIP_DELAY_MS } from "@/components/Tooltip";
import { TruncatedLabel } from "@/components/TruncatedLabel";
import { AgentSessionBadge } from "@/components/AgentSessionBadge";
import { ProviderLimitBadge } from "@/components/ProviderLimitBadge";
import { PoolIndicator } from "@/components/PoolIndicator";
import { ViewLegend } from "@/components/ViewLegend";
import { useAgentSessionStates, useElementSessionStates } from "./useAgentSessionStates";
import { useProviderLimitWaits } from "./useProviderLimitWaits";
import {
  INTERFACE_LANGUAGE,
  LOADING_TIMEOUT_MS,
  TRACE_MAP_BUDGET,
  legendEntries,
  uiText,
} from "@/config/uiPresentation";
import { orgGraphLegendKeys, traceMapLegendKeys } from "@/graph/legendKeys";
import { timelineLegendKeys } from "@/views/timeline/legendKeys";
import {
  AGENT_COLOR_PALETTE,
  ASPECT_LABELS,
  STATUS_COLORS,
  colorForAgent,
  colors,
  font,
  radii,
  spacing,
} from "@/styles/theme";
import * as reactFlowModule from "@xyflow/react";
import { GraphCanvas } from "@/components/graph/GraphCanvas";
import { GraphToolbar } from "@/components/graph/GraphToolbar";
import { GraphInspector } from "@/components/graph/GraphInspector";
import { ElementDetail } from "@/components/ElementDetail";
import { DutySummaryPanel } from "@/views/inbox/DutySummaryPanel";
import { buildGraph, HIERARCHY_REL_TYPE, DERIVED_FROM_REL_TYPE } from "@/graph/model";
import { computeHealth, applyHealth, REQUIREMENT_ASPECTS } from "@/graph/health";
import { applyFilters } from "@/graph/filters";
import { applyProfile, deriveProfiles } from "@/graph/profile";
import { chainOrder } from "@/graph/chainOrder";
import {
  columnIndexFor,
  computeLayeredPositions,
  defaultLayout,
  gridFallbackLayout,
  layeredLayout,
} from "@/graph/layout";
import {
  registerDetailSection,
  registerDiagramOverlay,
  registerNodeRenderer,
  registerHeaderAction,
  registerSection,
  registerView,
  registerViewTab,
  registerViewTools,
  getRegisteredViewIds,
} from "./registry";
import type { SectionView } from "./types";
import { withHostChrome } from "./atlasEmbedding";
import { AspectOverviewView } from "@/views/AspectOverviewView";

/** Plugin views use the shell registry, with Atlas's bare registration providing
 * both Design × Graph tiles. @implements REQ-178 @implements REQ-180
 * @implements REQ-232 — the host owns the Model and Traces view names and tips;
 * their ids remain atlas and trace. */
export function registerViewForPlugins(
  args: { sectionId: string; view: SectionView; replace?: string[] } | SectionView,
): void {
  if ("view" in args && typeof (args as { view?: unknown }).view === "object") {
    registerView(args as { sectionId: string; view: SectionView; replace?: string[] });
    return;
  }
  const view = args as SectionView;
  const atlasSlot = view.id === "atlas" && view.timeAxis === "design" && view.mediaAxis === "image";
  const component = atlasSlot ? withHostChrome(view.component) : view.component;
  // @implements REQ-175 — host-chrome mode; a tree aspect pick becomes Atlas's selectedId.
  registerView({
    sectionId: "spec",
    view: atlasSlot
      ? { ...view, label: "Model", tip: "Model", hostsToolbar: true, followsTreeAspect: true, component }
      : view,
    replace: [],
  });
  // @implements REQ-178 @implements REQ-180 @implements SRC-781 — the Traces tile mounts the same embedded Model in its traces view.
  if (atlasSlot) {
    registerView({
      sectionId: "spec",
      view: {
        ...view,
        id: "trace",
        label: "Traces",
        tip: "Traces",
        hostsToolbar: true,
        followsTreeAspect: true,
        ownInspector: true,
        component,
      },
      replace: [],
    });
    // WID-081 is a distinct overview, not the Atlas Traces representation.
    registerView({
      sectionId: "spec",
      view: {
        id: "overview",
        label: "Overview",
        tip: "Top-level elements by aspect, with health and counted links.",
        component: AspectOverviewView,
        timeAxis: "design",
        mediaAxis: "image",
        followsTreeAspect: true,
        ownInspector: true,
      },
    });
  }
}
import { registerOwnerInboxSource, useOwnerInboxItems } from "./ownerInboxSelector";
import {
  OWNER_INBOX_ACTION_HANDLERS,
  allowedOwnerInboxActions,
  registerOwnerInboxActionCall,
} from "./ownerInboxActions";
import {
  breakpointCardMenuActions,
  breakpointInspectorActions,
  createRemoveFlow,
  removeConfirmation,
} from "./breakpointRemoval";
import {
  obsoleteToggleConfirmation,
  obsoleteToggleRequest,
  toggledLifecycleState,
} from "./breakpointObsoleteToggle";
import {
  applyBreakpointFocusHandoff,
  planBreakpointFocusHandoff,
  resolveBreakpointFocusTarget,
  useBreakpointPostActionFocus,
} from "./breakpointPostActionFocus";
import {
  applyRemovalToInspector,
  breakpointFromSearch,
  clearBreakpointDeepLink,
  isRemovedBreakpoint,
  readOnlyControlProps,
} from "./breakpointRemovedState";
import { RemovedBreakpointPanel } from "@/components/breakpoints/RemovedBreakpointPanel";
import { RemoveBreakpointDialog } from "@/components/breakpoints/RemoveBreakpointDialog";
import { RemoveBreakpointError } from "@/components/breakpoints/RemoveBreakpointError";
import { ObsoleteToggleDialog } from "@/components/breakpoints/ObsoleteToggleDialog";
import { BreakpointCardMenu } from "@/components/breakpoints/BreakpointCardMenu";
import { BreakpointInspectorActions } from "@/components/breakpoints/BreakpointInspectorActions";
import { pluginsState, type PluginsState } from "./pluginLoader";
import { createAtlasHost, type AtlasHostGlobals } from "./atlasHost";

/** Kept in sync with `package.json`'s `version` by hand (a JSON import
 * here would work too, but a plain constant avoids any bundler edge case
 * with `resolveJsonModule` inside a "use client" module included in both
 * the Next.js build and `vitest`). */
export const SHELL_VERSION = "1.4.0";

export interface ShellGlobal {
  version: string;
  React: typeof React;
  ReactDOM: typeof ReactDOM;
  jsxRuntime: typeof JsxRuntime;
  /** SRC-BUG-597 (operator hotfix 19.10): the Codex atlas bundle reads the host's whole `@xyflow/react`
   *  module as `window.__specEditor.xyflow` (its shim `plugins/atlas/src/plugin/shims/xyflow.ts`); the same
   *  instance as `ui.reactFlow` (COM-1506), which stays for the Cycle plugin.
   *  @implements COM-1530 — loading the atlas plugin reports no error. */
  xyflow: typeof reactFlowModule;
  api: {
    registerSection: typeof registerSection;
    /** @implements COM-1507 — add a view to a section, optionally replacing named views atomically. */
    registerView: typeof registerViewForPlugins;
    registerHeaderAction: typeof registerHeaderAction;
    registerDiagramOverlay: typeof registerDiagramOverlay;
    registerNodeRenderer: typeof registerNodeRenderer;
    registerDetailSection: typeof registerDetailSection;
    /** Beyond the four named in the phase 11.3a brief — needed so a plugin can
     * add "⟲ Reengineer from code…" to the shell-owned Diagram/Trace
     * views' panel header without the shell importing anything
     * from a plugin. See `shell/types.ts`'s `ViewToolsRegistration` doc comment. */
    registerViewTools: typeof registerViewTools;
    /** @implements COM-2118 — a tab inside an existing view (Benchmark inside Delivery), never a view of its own. */
    registerViewTab: typeof registerViewTab;
    /** @implements COM-669 — read-only list of registered view ids. */
    getRegisteredViewIds: typeof getRegisteredViewIds;
    /** COM-176's extension point: a bundle contributes its own pending-owner
     * items (gates, blocked work, failed tasks) into the ONE shared
     * selector instead of standing up a second one. */
    registerOwnerInboxSource: typeof registerOwnerInboxSource;
    /** COM-177's extension point: a bundle wires the backend call behind an
     * action whose tool the open-source core doesn't own (a gate decision),
     * so both entry points still run the one shared handler. */
    registerOwnerInboxActionCall: typeof registerOwnerInboxActionCall;
    /** The shared actions module itself (COM-177) — the delivery inspector
     * acts on a pending item through these handlers, the same ones the
     * Owner Inbox rows use. */
    ownerInboxActions: {
      handlers: typeof OWNER_INBOX_ACTION_HANDLERS;
      allowedFor: typeof allowedOwnerInboxActions;
    };
    /** CON-006's contract: where the destructive "Remove" entry sits in the
     * breakpoint card menu and the inspector, what its confirmation says,
     * and the flow that guarantees a single activation only ever opens that
     * confirmation — the board renders from this instead of restating the
     * placement and the confirmation step per entry point.
     *
     * `createFlow`'s `retry`/`dismissError` and `failed` state are CON-012's
     * contract: `ui.RemoveBreakpointError` is what the board renders from
     * `failed`, calling `retry()`/`dismissError()` rather than the board
     * re-deciding what either does. */
    breakpointRemoval: {
      cardMenuActions: typeof breakpointCardMenuActions;
      inspectorActions: typeof breakpointInspectorActions;
      confirmation: typeof removeConfirmation;
      createFlow: typeof createRemoveFlow;
    };
    /** CON-005's trigger contract: what one activation of the reversible
     * "Mark obsolete"/"Restore" entry hands to the board's action handler —
     * the breakpoint id, the toggled value a confirm would write, and the
     * element focus returns to. Both surfaces build their request with it, so
     * the board needs no per-surface branch. */
    breakpointObsoleteToggle: {
      request: typeof obsoleteToggleRequest;
      toggledState: typeof toggledLifecycleState;
      /** CON-005's mandatory confirmation step copy — what
       * `ui.ObsoleteToggleDialog` renders, so the board asks for this
       * instead of restating the wording per entry point. */
      confirmation: typeof obsoleteToggleConfirmation;
    };
    /** CON-002's post-action clause, which neither lifecycle path can honour
     * on its own because the control it was invoked from has usually gone
     * with the card: the Breakpoints Column plans where focus lands while the
     * acting card is still listed, and places it once the column has
     * re-rendered — the next remaining card's trigger, or the column header
     * when none remains. One helper for the reversible action and the
     * removal alike. */
    breakpointPostActionFocus: {
      plan: typeof planBreakpointFocusHandoff;
      resolveTarget: typeof resolveBreakpointFocusTarget;
      apply: typeof applyBreakpointFocusHandoff;
    };
    /** CON-011's inspector clauses: the removal outcome the control that
     * triggered it cannot apply itself (the Breakpoint Inspector showing the
     * removed breakpoint closes and `?breakpoint=<id>` leaves the URL in
     * place), and the far end of that link — recognising a removed record so
     * the inspector answers a stale link with the read-only state
     * (`ui.RemovedBreakpointPanel`) instead of a 404, with every mutating
     * control taking the same `readOnlyProps`. */
    breakpointRemovedState: {
      applyToInspector: typeof applyRemovalToInspector;
      fromSearch: typeof breakpointFromSearch;
      clearDeepLink: typeof clearBreakpointDeepLink;
      isRemoved: typeof isRemovedBreakpoint;
      readOnlyProps: typeof readOnlyControlProps;
    };
  };
  hooks: {
    useMcp: typeof useMcp;
    useSseEvents: typeof useSseEvents;
    /** The one shared pending-owner-items selector (COM-176) — its `items`,
     * `activeCount` and `refresh`. */
    useOwnerInboxItems: typeof useOwnerInboxItems;
    /** The shared "selected element" / "current view" store — see
     * `shell/selection.ts`'s doc comment for why a header action/view
     * tool/sidebar tree needs this instead of a bespoke callback prop. */
    useSelection: typeof useSelection;
    /** WID-015: the newest `AgentSessionState` (ENT-012) per agent,
     * recomputed from the live journal stream — so a sidebar tree row's
     * session icon follows the agent without a manual refresh. */
    useAgentSessionStates: typeof useAgentSessionStates;
    /** WID-049: the SAME `AgentSessionState` (ENT-012) keyed per element
     * id instead of per agent — so a delivery-board card marks the session
     * working on its element with the shared indicator, off the shared
     * store, rather than a per-view UI state of the board's own. */
    useElementSessionStates: typeof useElementSessionStates;
    /** CON-002's post-action focus handoff, wired for a React column: one
     * `actionCompleted(id, action)` call per completed action from either
     * path, the `completedAction` signal every card menu closes itself on,
     * and the focus move applied once the column has re-rendered. */
    useBreakpointPostActionFocus: typeof useBreakpointPostActionFocus;
    /** WID-043: the roles currently waiting out a provider limit, per role,
     * folded live from COM-088's `provider/rate_limited` / `provider/resumed`
     * pair — so the inspector's and the engine strip's indicator appears and
     * clears itself without a reload. */
    useProviderLimitWaits: typeof useProviderLimitWaits;
  };
  ui: {
    LoadingState: typeof LoadingState;
    ErrorBanner: typeof ErrorBanner;
    EmptyState: typeof EmptyState;
    ConfirmDialog: typeof ConfirmDialog;
    /** CON-006's confirmation, rendered identically from the card menu and
     * from the inspector — Cancel default-focused, Escape cancelling,
     * focus handed back to the trigger that opened it. */
    RemoveBreakpointDialog: typeof RemoveBreakpointDialog;
    /** CON-012's non-blocking error, shown in place of the confirmation once
     * a confirmed write has failed: names the breakpoint, offers Retry
     * (the same write again, no confirmation reopened) and a dismiss that
     * issues no further write. Reads `createFlow`'s `failed` state. */
    RemoveBreakpointError: typeof RemoveBreakpointError;
    /** CON-005's confirmation, rendered identically from the card menu and
     * from the inspector — Cancel default-focused, Escape cancelling with
     * no persistence call, focus handed back to the invoking trigger. */
    ObsoleteToggleDialog: typeof ObsoleteToggleDialog;
    /** CON-002's card menu, with CON-005's reversible entry first and
     * "Remove" last, and CON-003's mirror of the same two actions in the
     * inspector — the board renders these instead of rebuilding either
     * surface, so the obsolete-toggle trigger is the same in both. */
    BreakpointCardMenu: typeof BreakpointCardMenu;
    BreakpointInspectorActions: typeof BreakpointInspectorActions;
    /** CON-011's read-only state, which the inspector renders INSTEAD of
     * those actions once the breakpoint it was asked for is removed: the
     * retained context, transcript and occurrence history, and no control at
     * all — least of all a restore. */
    RemovedBreakpointPanel: typeof RemovedBreakpointPanel;
    SearchPicker: typeof SearchPicker;
    AccessibleModal: typeof AccessibleModal;
    tooltips: { attr: typeof TOOLTIP_ATTR; delayMs: typeof TOOLTIP_DELAY_MS };
    /** Ellipsized sidebar-tree label with the shared delayed tooltip —
     * every tree label, the shell's own and a plugin's, goes through
     * this one component so they all behave identically (same delay,
     * same single layer). See `components/TruncatedLabel.tsx`. */
    TruncatedLabel: typeof TruncatedLabel;
    /** WID-049's session-state indicator — the SAME icons and colours the
     * Agents inspector shows, so a plugin's Agents tree (WID-015) marks a
     * session's state identically instead of inventing a second icon
     * set. */
    AgentSessionBadge: typeof AgentSessionBadge;
    /** WID-043's waiting-for-reset indicator — a role paused on a provider
     * limit, shown as its own state and deliberately unlike "error" or
     * "blocked"; `compact` is the engine strip's icon-only form. */
    ProviderLimitBadge: typeof ProviderLimitBadge;
    PoolIndicator: typeof PoolIndicator;
    /** The legend every graphical view renders inside its own area, plus the
     * helpers that say which notations the data on screen uses (REQ-056) —
     * one implementation, so the Timeline/Trace map/org graph all explain the
     * same notation with the same wording out of the presentation config. */
    ViewLegend: typeof ViewLegend;
    legendKeys: {
      traceMap: typeof traceMapLegendKeys;
      orgGraph: typeof orgGraphLegendKeys;
      timeline: typeof timelineLegendKeys;
    };
    /** `config/ui-presentation.json`, the declarative presentation config:
     * the single interface language and its labels (REQ-055), the loading
     * limit (CON-020), the legend definitions (REQ-056) and the Trace map
     * start budget (WID-077). A view — the shell's own or a plugin's — reads
     * presentation decisions from here instead of hard-coding them. */
    presentation: {
      language: typeof INTERFACE_LANGUAGE;
      loadingTimeoutMs: typeof LOADING_TIMEOUT_MS;
      traceMapBudget: typeof TRACE_MAP_BUDGET;
      uiText: typeof uiText;
      legendEntries: typeof legendEntries;
    };
    theme: { colors: typeof colors; spacing: typeof spacing; radii: typeof radii; font: typeof font };
    STATUS_COLORS: typeof STATUS_COLORS;
    ASPECT_LABELS: typeof ASPECT_LABELS;
    AGENT_COLOR_PALETTE: typeof AGENT_COLOR_PALETTE;
    colorForAgent: typeof colorForAgent;
    /** Shared graph-canvas foundation (`graph/` is generic — no the plugin
     * knowledge in it) — a plugin's own Agents/Runs/Pipeline-plan graphs, and
     * the Trace Map's own overlays, are built on this instead of each
     * bundling their own copy. */
    GraphCanvas: typeof GraphCanvas;
    GraphToolbar: typeof GraphToolbar;
    GraphInspector: typeof GraphInspector;
    /** The spec-only Element Detail panel — the plugin's `PipelineView`'s own
     * change inspector uses this the same way the shell's own
     * `GraphInspector` does. */
    ElementDetail: typeof ElementDetail;
    /** COM-356: the Inbox duty summary panel itself, so the Ops section
     * mounts the very same component (same interval picker, same server
     * assembly) rather than a second copy. */
    DutySummaryPanel: typeof DutySummaryPanel;
    /** COM-1506 @implements COM-1506: the whole `@xyflow/react` module of the host — the plugin's custom node
     * cards (`AgentNodeCard`/`RunNodeCard`/`PlanTaskNodeCard`, rendered
     * INSIDE the shell's `GraphCanvas` via its `nodeRenderer` prop) must
     * use the exact same `@xyflow/react` module instance `GraphCanvas`
     * itself renders with — React Flow's `<Handle>` talks to internal
     * context from its own module instance, so a second, separately-
     * bundled copy of `@xyflow/react` in the plugin bundle would not
     * interoperate with the shell's `<ReactFlow>` tree. */
    reactFlow: typeof reactFlowModule;
    graph: {
      buildGraph: typeof buildGraph;
      HIERARCHY_REL_TYPE: typeof HIERARCHY_REL_TYPE;
      DERIVED_FROM_REL_TYPE: typeof DERIVED_FROM_REL_TYPE;
      computeHealth: typeof computeHealth;
      applyHealth: typeof applyHealth;
      REQUIREMENT_ASPECTS: typeof REQUIREMENT_ASPECTS;
      applyFilters: typeof applyFilters;
      layeredLayout: typeof layeredLayout;
      defaultLayout: typeof defaultLayout;
      gridFallbackLayout: typeof gridFallbackLayout;
      computeLayeredPositions: typeof computeLayeredPositions;
      columnIndexFor: typeof columnIndexFor;
      /** @implements COM-1096 — the core pipeline's derived-default profiles. */
      deriveProfiles: typeof deriveProfiles;
      /** @implements COM-1096 — projects elements onto a profile's nodes/edges. */
      applyProfile: typeof applyProfile;
      /** @implements COM-1096 — the single `next`-chain step ordering. */
      chainOrder: typeof chainOrder;
    };
  };
  mcp: {
    getMcpBaseUrl: typeof getMcpBaseUrl;
    getMcpUrl: typeof getMcpUrl;
    /** REQ-038: the ONE `list_all_elements` fetch of a page load. A plugin
     * view (Delivery, Timeline, Observability, ...) mounts on the same
     * page as the shell's own tree/validation panel, so it must read the
     * list through this — invoking the MCP tool itself on its own client
     * would be a second round-trip for the same page load. Shared through
     * the shell global rather than a same-path import because a plugin
     * bundle is loaded separately and would otherwise get its own module
     * instance (and its own cache). See `mcp/elementList.ts`. */
    fetchElementList: typeof fetchElementList;
    invalidateElementList: typeof invalidateElementList;
    reloadElementList: typeof reloadElementList;
    /** The light list (`fields: "tree"`: no relationships, tags,
     * covered_by or derived_from) the shell's own tree reads — for a view
     * that needs no links; same caching rules as the full list. */
    fetchElementTree: typeof fetchElementTree;
    reloadElementTree: typeof reloadElementTree;
  };
  /** @implements COM-1531, REQ-164 — the full AtlasHostApi bridge: loadSnapshot/loadElement plus subscribe, editing, loadCoverage, overlays, speech, reportMetrics. */
  atlas: AtlasHostGlobals["atlas"];
  /** The plugin loader's own status contract — see
   * `shell/pluginLoader.ts`'s `PluginsState` doc comment. Literally the
   * SAME object as that module's `pluginsState` singleton (mutated in
   * place as loading proceeds), just also reachable off `window.__specEditor`
   * for anything (an e2e test's `page.wait_for_function`, in particular)
   * that only has the global, not an ES import. */
  plugins: PluginsState;
}

let installed: ShellGlobal | null = null;

/** Build (once) and assign `window.__specEditor`. Idempotent — a second
 * call (e.g. React Fast Refresh re-running `_app.tsx`'s module body in
 * dev) returns the already-installed object rather than replacing it,
 * since plugin bundles may already hold a reference to it. */
export function installShellGlobal(): ShellGlobal {
  if (installed) return installed;

  const shell: ShellGlobal = {
    version: SHELL_VERSION,
    React,
    ReactDOM,
    jsxRuntime: JsxRuntime,
    xyflow: reactFlowModule,
    api: {
      registerSection,
      registerView: registerViewForPlugins,
      registerHeaderAction,
      registerDiagramOverlay,
      registerNodeRenderer,
      registerDetailSection,
      registerViewTools,
      registerViewTab,
      getRegisteredViewIds,
      registerOwnerInboxSource,
      registerOwnerInboxActionCall,
      ownerInboxActions: {
        handlers: OWNER_INBOX_ACTION_HANDLERS,
        allowedFor: allowedOwnerInboxActions,
      },
      breakpointRemoval: {
        cardMenuActions: breakpointCardMenuActions,
        inspectorActions: breakpointInspectorActions,
        confirmation: removeConfirmation,
        createFlow: createRemoveFlow,
      },
      breakpointObsoleteToggle: {
        request: obsoleteToggleRequest,
        toggledState: toggledLifecycleState,
        confirmation: obsoleteToggleConfirmation,
      },
      breakpointPostActionFocus: {
        plan: planBreakpointFocusHandoff,
        resolveTarget: resolveBreakpointFocusTarget,
        apply: applyBreakpointFocusHandoff,
      },
      breakpointRemovedState: {
        applyToInspector: applyRemovalToInspector,
        fromSearch: breakpointFromSearch,
        clearDeepLink: clearBreakpointDeepLink,
        isRemoved: isRemovedBreakpoint,
        readOnlyProps: readOnlyControlProps,
      },
    },
    hooks: {
      useMcp,
      useSseEvents,
      useOwnerInboxItems,
      useSelection,
      useAgentSessionStates,
      useElementSessionStates,
      useBreakpointPostActionFocus,
      useProviderLimitWaits,
    },
    ui: {
      LoadingState,
      ErrorBanner,
      EmptyState,
      ConfirmDialog,
      RemoveBreakpointDialog,
      RemoveBreakpointError,
      ObsoleteToggleDialog,
      BreakpointCardMenu,
      BreakpointInspectorActions,
      RemovedBreakpointPanel,
      SearchPicker,
      AccessibleModal,
      tooltips: { attr: TOOLTIP_ATTR, delayMs: TOOLTIP_DELAY_MS },
      TruncatedLabel,
      AgentSessionBadge,
      ProviderLimitBadge,
      PoolIndicator,
      ViewLegend,
      legendKeys: {
        traceMap: traceMapLegendKeys,
        orgGraph: orgGraphLegendKeys,
        timeline: timelineLegendKeys,
      },
      presentation: {
        language: INTERFACE_LANGUAGE,
        loadingTimeoutMs: LOADING_TIMEOUT_MS,
        traceMapBudget: TRACE_MAP_BUDGET,
        uiText,
        legendEntries,
      },
      theme: { colors, spacing, radii, font },
      STATUS_COLORS,
      ASPECT_LABELS,
      AGENT_COLOR_PALETTE,
      colorForAgent,
      GraphCanvas,
      GraphToolbar,
      GraphInspector,
      ElementDetail,
      DutySummaryPanel,
      reactFlow: reactFlowModule,
      graph: {
        buildGraph,
        HIERARCHY_REL_TYPE,
        DERIVED_FROM_REL_TYPE,
        computeHealth,
        applyHealth,
        REQUIREMENT_ASPECTS,
        applyFilters,
        layeredLayout,
        defaultLayout,
        gridFallbackLayout,
        computeLayeredPositions,
        columnIndexFor,
        deriveProfiles,
        applyProfile,
        chainOrder,
      },
    },
    mcp: {
      getMcpBaseUrl,
      getMcpUrl,
      fetchElementList,
      invalidateElementList,
      reloadElementList,
      fetchElementTree,
      reloadElementTree,
    },
    atlas: createAtlasHost(),
    plugins: pluginsState,
  };

  if (typeof window !== "undefined") {
    window.__specEditor = shell;
  }
  installed = shell;
  return shell;
}

declare global {
  interface Window {
    __specEditor: ShellGlobal;
  }
}
