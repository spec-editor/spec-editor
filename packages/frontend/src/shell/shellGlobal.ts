"use client";

/**
 * shell/shellGlobal.ts — builds `window.__specEditor`, the object every
 * plugin UI bundle's `register(shell)` receives (and that Pro's own Vite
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
import { LoadingState, ErrorBanner, EmptyState } from "@/components/ui";
import { ConfirmDialog } from "@/components/edit/ConfirmDialog";
import { SearchPicker } from "@/components/edit/SearchPicker";
import { TOOLTIP_ATTR, TOOLTIP_DELAY_MS } from "@/components/Tooltip";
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
import { Handle, Position } from "@xyflow/react";
import { GraphCanvas } from "@/components/graph/GraphCanvas";
import { GraphToolbar } from "@/components/graph/GraphToolbar";
import { GraphInspector } from "@/components/graph/GraphInspector";
import { ElementDetail } from "@/components/ElementDetail";
import { buildGraph, HIERARCHY_REL_TYPE, DERIVED_FROM_REL_TYPE } from "@/graph/model";
import { computeHealth, applyHealth, REQUIREMENT_ASPECTS } from "@/graph/health";
import { applyFilters } from "@/graph/filters";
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
  registerHeaderAction,
  registerSection,
  registerViewTools,
} from "./registry";
import { pluginsState, type PluginsState } from "./pluginLoader";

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
  api: {
    registerSection: typeof registerSection;
    registerHeaderAction: typeof registerHeaderAction;
    registerDiagramOverlay: typeof registerDiagramOverlay;
    registerDetailSection: typeof registerDetailSection;
    /** Beyond the four named in the phase 11.3a brief — needed so Pro can
     * add "⟲ Reengineer from code…" to the shell-owned Diagram/Trace
     * views' `.viewbar-tools` slot without the shell importing anything
     * Pro. See `shell/types.ts`'s `ViewToolsRegistration` doc comment. */
    registerViewTools: typeof registerViewTools;
  };
  hooks: {
    useMcp: typeof useMcp;
    useSseEvents: typeof useSseEvents;
    /** The shared "selected element" / "current view" store — see
     * `shell/selection.ts`'s doc comment for why a header action/view
     * tool/sidebar tree needs this instead of a bespoke callback prop. */
    useSelection: typeof useSelection;
  };
  ui: {
    LoadingState: typeof LoadingState;
    ErrorBanner: typeof ErrorBanner;
    EmptyState: typeof EmptyState;
    ConfirmDialog: typeof ConfirmDialog;
    SearchPicker: typeof SearchPicker;
    tooltips: { attr: typeof TOOLTIP_ATTR; delayMs: typeof TOOLTIP_DELAY_MS };
    theme: { colors: typeof colors; spacing: typeof spacing; radii: typeof radii; font: typeof font };
    STATUS_COLORS: typeof STATUS_COLORS;
    ASPECT_LABELS: typeof ASPECT_LABELS;
    AGENT_COLOR_PALETTE: typeof AGENT_COLOR_PALETTE;
    colorForAgent: typeof colorForAgent;
    /** Shared graph-canvas foundation (`graph/` is generic — no Pro
     * knowledge in it) — Pro's own Agents/Runs/Pipeline-plan graphs, and
     * the Trace Map's own overlays, are built on this instead of each
     * bundling their own copy. */
    GraphCanvas: typeof GraphCanvas;
    GraphToolbar: typeof GraphToolbar;
    GraphInspector: typeof GraphInspector;
    /** The spec-only Element Detail panel — Pro's `PipelineView`'s own
     * change inspector uses this the same way the shell's own
     * `GraphInspector` does. */
    ElementDetail: typeof ElementDetail;
    /** `@xyflow/react`'s own `Handle`/`Position` — Pro's custom node
     * cards (`AgentNodeCard`/`RunNodeCard`/`PlanTaskNodeCard`, rendered
     * INSIDE the shell's `GraphCanvas` via its `nodeRenderer` prop) must
     * use the exact same `@xyflow/react` module instance `GraphCanvas`
     * itself renders with — React Flow's `<Handle>` talks to internal
     * context from its own module instance, so a second, separately-
     * bundled copy of `@xyflow/react` in the Pro bundle would not
     * interoperate with the shell's `<ReactFlow>` tree. */
    reactFlow: { Handle: typeof Handle; Position: typeof Position };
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
    };
  };
  mcp: {
    getMcpBaseUrl: typeof getMcpBaseUrl;
    getMcpUrl: typeof getMcpUrl;
  };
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
    api: { registerSection, registerHeaderAction, registerDiagramOverlay, registerDetailSection, registerViewTools },
    hooks: { useMcp, useSseEvents, useSelection },
    ui: {
      LoadingState,
      ErrorBanner,
      EmptyState,
      ConfirmDialog,
      SearchPicker,
      tooltips: { attr: TOOLTIP_ATTR, delayMs: TOOLTIP_DELAY_MS },
      theme: { colors, spacing, radii, font },
      STATUS_COLORS,
      ASPECT_LABELS,
      AGENT_COLOR_PALETTE,
      colorForAgent,
      GraphCanvas,
      GraphToolbar,
      GraphInspector,
      ElementDetail,
      reactFlow: { Handle, Position },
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
      },
    },
    mcp: { getMcpBaseUrl, getMcpUrl },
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
