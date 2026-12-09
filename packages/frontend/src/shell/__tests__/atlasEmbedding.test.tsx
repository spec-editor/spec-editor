// @vitest-environment jsdom

/** @implements REQ-175 — the Atlas view runs in host-chrome mode and gets host theme tokens only. */
import { act, useEffect } from "react";
import { createPortal } from "react-dom";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { pluginsState } from "../pluginLoader";
import { ATLAS_HOST_THEME_TOKENS, withHostChrome } from "../atlasEmbedding";
import { findView } from "../registry";
import type { ViewComponentProps } from "../types";
import { registerViewForPlugins } from "../shellGlobal";
import { registerSpecSection } from "../specSection";
import { getAtlasEditMode, setAtlasEditMode } from "../atlasHost";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const originalStatus = pluginsState.status;
beforeEach(() => { pluginsState.status = "ready"; });
afterEach(() => { pluginsState.status = originalStatus; });

describe("withHostChrome", () => {
  /** @implements COM-1918 @implements COM-1532 */
  it("keeps native Edit changes connected to the session and does not remount Atlas", () => {
    setAtlasEditMode(false);
    let editingEnabled: boolean | undefined;
    const mount = vi.fn();
    const Wrapped = withHostChrome(((props: { editingEnabled: boolean }) => {
      editingEnabled = props.editingEnabled;
      useEffect(mount, []);
      return null;
    }) as never);
    const toolbarHost = document.createElement("div");
    const root = createRoot(document.createElement("div"));
    const props = { selectedId: null, onSelect: () => {}, setViewMode: () => {}, window: "24h", toolbarHost };
    const input = () => toolbarHost.querySelector('input[role="switch"]') as HTMLInputElement;
    try {
      act(() => root.render(<Wrapped {...props} />));
      expect(input().checked).toBe(false);
      expect(editingEnabled).toBe(false);
      expect(toolbarHost.querySelector('[data-spec-id="CON-190"]')?.textContent).toBe("Edit");

      act(() => input().click());
      expect(input().checked).toBe(true);
      expect(editingEnabled).toBe(true);
      expect(getAtlasEditMode()).toBe(true);
      expect(sessionStorage.getItem("specEditor.atlasEdit")).toBe("1");
      expect(mount).toHaveBeenCalledTimes(1);

      act(() => root.render(null));
      act(() => root.render(<Wrapped {...props} />));
      expect(input().checked).toBe(true);
      expect(editingEnabled).toBe(true);

      act(() => (toolbarHost.querySelector("label") as HTMLLabelElement).click());
      expect(input().checked).toBe(false);
      expect(editingEnabled).toBe(false);
      expect(sessionStorage.getItem("specEditor.atlasEdit")).toBe("0");
      expect(mount).toHaveBeenCalledTimes(2);
    } finally {
      act(() => root.unmount());
      setAtlasEditMode(false);
    }
  });

  it("passes features.chrome = host and the current theme to the plugin view", () => {
    let seen: Record<string, unknown> = {};
    const Inner = (props: Record<string, unknown>) => {
      seen = props;
      return null;
    };
    const Wrapped = withHostChrome(Inner as never);
    const root = createRoot(document.createElement("div"));
    act(() => root.render(<Wrapped {...({ selectedId: "REQ-1" } as unknown as ViewComponentProps)} />));
    act(() => root.unmount());
    expect((seen.features as { chrome: string }).chrome).toBe("host");
    expect(seen.chrome).toBe("host");
    expect(seen.selectedId).toBe("REQ-1");
    expect(["light", "dark"]).toContain(seen.theme);
  });

  it("renders Atlas controls into the current host container when it changes", () => {
    const Inner = ({ toolbarContainer }: { toolbarContainer?: HTMLElement | null }) =>
      toolbarContainer ? createPortal(<button>Atlas control</button>, toolbarContainer) : null;
    const Wrapped = withHostChrome(Inner as never);
    const el = document.createElement("div");
    const firstHost = document.createElement("div");
    const nextHost = document.createElement("div");
    const root = createRoot(el);
    const props = { selectedId: null, onSelect: () => {}, setViewMode: () => {}, window: "24h" };
    try {
      act(() => root.render(<Wrapped {...props} toolbarHost={null} />));
      act(() => root.render(<Wrapped {...props} toolbarHost={firstHost} />));
      expect(firstHost.querySelector("button")?.textContent).toBe("Atlas control");

      act(() => root.render(<Wrapped {...props} toolbarHost={nextHost} />));
      expect(firstHost.querySelector("button")).toBeNull();
      expect(nextHost.querySelector("button")?.textContent).toBe("Atlas control");
    } finally {
      act(() => root.unmount());
    }
    expect(nextHost.querySelector("button")).toBeNull();
  });

  it("registers the bare Atlas view host-chrome wrapped, following the tree aspect", () => {
    registerSpecSection();
    registerViewForPlugins({ id: "atlas", label: "Atlas", tip: "t", timeAxis: "design", mediaAxis: "image", component: () => null });
    const view = findView("atlas")?.view;
    expect(view?.followsTreeAspect).toBe(true);
    expect(view?.hostsToolbar).toBe(true);
    expect(findView("trace")?.view.component).toBe(view?.component);
    const overview = findView("overview")?.view;
    expect(overview?.followsTreeAspect).toBe(true);
    expect(overview?.timeAxis).toBe("design");
    expect(overview?.mediaAxis).toBe("image");
    expect(overview?.component).not.toBe(view?.component);
  });

  it("renders no host view header: Project overview is the plugin's root crumb", () => {
    const Wrapped = withHostChrome((() => null) as never);
    const el = document.createElement("div");
    const root = createRoot(el);
    act(() => root.render(<Wrapped {...({ selectedId: "REQ-1", onSelect: () => {} } as unknown as ViewComponentProps)} />));
    expect(el.querySelector('[data-testid="atlas-project-overview"]')).toBeNull();
    expect(el.querySelector(".atlas-view-header")).toBeNull();
    act(() => root.unmount());
  });

  it("maps every atlas token, status tokens included, to a host var() and no literal colour", () => {
    expect(Object.keys(ATLAS_HOST_THEME_TOKENS)).toEqual(
      expect.arrayContaining(["--se-atlas-status-confirmed", "--se-atlas-status-tested", "--se-atlas-status-blocked"]),
    );
    for (const v of Object.values(ATLAS_HOST_THEME_TOKENS)) expect(v).toMatch(/^var\(--[a-z-]+\)$/);
  });
});

/** @implements REQ-180 — launch resolution, controlled navigation, and bundle notices. */
describe("Atlas tile navigation", () => {
  const originalResults = pluginsState.results;
  const originalShell = window.__specEditor;
  afterEach(() => {
    pluginsState.results = originalResults;
    window.__specEditor = originalShell;
  });
  function bundle(version = "0.2.0") {
    pluginsState.results = [{ manifestUrl: "/atlas/manifest.json", manifest: { name: "atlas", version, entry: "atlas.js" } }];
  }
  const base = { selectedId: "REQ-1", onSelect: () => {}, setViewMode: vi.fn(), window: "24h" };

  it("keeps Traces inspector picks inside its tree scope while Model picks follow the tree", async () => {
    bundle();
    window.__specEditor = { atlas: { loadPrepared: async () => ({ projectId: "project-a", fixtures: [
      { validation: { view: { id: "trace-view", projectId: "project-a", traces: {} } } },
    ] }) } } as never;
    let picked!: (id: string | null) => void;
    const Wrapped = withHostChrome(((props: ViewComponentProps) => { picked = props.onSelect; return null; }) as never);
    const root = createRoot(document.createElement("div"));
    const onSelect = vi.fn();
    try {
      await act(async () => root.render(<Wrapped {...base} onSelect={onSelect} viewMode="trace" />));
      act(() => picked("IMP-1"));
      expect(onSelect).not.toHaveBeenCalled();
      await act(async () => root.render(<Wrapped {...base} onSelect={onSelect} viewMode="atlas" />));
      act(() => picked("IMP-1"));
      expect(onSelect).toHaveBeenCalledWith("IMP-1");
    } finally { act(() => root.unmount()); }
  });

  it("opens Model without requesting the prepared traces catalogue", async () => {
    bundle();
    const loadPrepared = vi.fn(() => new Promise<never>(() => {}));
    window.__specEditor = { atlas: { loadPrepared } } as never;
    const mounted = vi.fn();
    const Wrapped = withHostChrome(((props: any) => { mounted(props.initialView); return null; }) as never);
    const root = createRoot(document.createElement("div"));
    try {
      await act(async () => root.render(<Wrapped {...base} viewMode="atlas" />));
      expect(mounted).toHaveBeenCalledWith({});
      expect(loadPrepared).not.toHaveBeenCalled();
    } finally { act(() => root.unmount()); }
  });

  it("waits for plugin discovery before reading launch options or showing a version notice", async () => {
    const originalReady = pluginsState.ready;
    let finish!: () => void;
    pluginsState.status = "loading";
    pluginsState.results = [];
    pluginsState.ready = new Promise<void>(resolve => { finish = resolve; });
    const mounted = vi.fn();
    const Wrapped = withHostChrome(((props: any) => { mounted(props.initialView); return null; }) as never);
    const root = createRoot(document.createElement("div")), toolbarHost = document.createElement("div");
    try {
      act(() => root.render(<Wrapped {...base} viewMode="trace" toolbarHost={toolbarHost} />));
      expect(mounted).not.toHaveBeenCalled();
      expect(toolbarHost.textContent).toBe("");
      bundle();
      pluginsState.status = "ready";
      await act(async () => finish());
      expect(mounted).toHaveBeenCalledWith({ representation: "traces" });
      expect(toolbarHost.textContent).toBe("Edit");
    } finally {
      act(() => root.unmount());
      pluginsState.ready = originalReady;
    }
  });

  it("cancels pending catalogue loads on unmount", async () => {
    bundle();
    let complete!: (value: { projectId: string; fixtures: [] }) => void;
    const loadPrepared = vi.fn((_signal?: AbortSignal) => new Promise<{ projectId: string; fixtures: [] }>(resolve => { complete = resolve; }));
    window.__specEditor = { atlas: { loadPrepared } } as never;
    const mounted = vi.fn();
    const Wrapped = withHostChrome((() => { mounted(); return null; }) as never);
    const root = createRoot(document.createElement("div"));
    act(() => root.render(<Wrapped {...base} viewMode="trace" />));
    expect(mounted).not.toHaveBeenCalled();
    act(() => root.unmount());
    expect(loadPrepared.mock.calls[0][0]?.aborted).toBe(true);
    await act(async () => complete({ projectId: "project-a", fixtures: [] }));
    expect(mounted).not.toHaveBeenCalled();
  });

  it("mounts a fresh prepared view when the catalogue project changes", async () => {
    bundle();
    const host = (projectId: string) => ({ atlas: { loadPrepared: async () => ({ projectId, fixtures: [
      { validation: { view: { id: "shared-view-id", projectId, traces: {} } } },
    ] }) } });
    let launches = 0;
    let initialView: unknown;
    const Wrapped = withHostChrome(((props: any) => {
      initialView = props.initialView;
      useEffect(() => { launches++; }, []);
      return null;
    }) as never);
    const root = createRoot(document.createElement("div"));
    try {
      window.__specEditor = host("project-a") as never;
      await act(async () => root.render(<Wrapped {...base} viewMode="trace" />));
      expect(launches).toBe(1);
      window.__specEditor = host("project-b") as never;
      await act(async () => root.render(<Wrapped {...base} viewMode="trace" />));
      expect(launches).toBe(2);
      expect(initialView).toEqual({ viewId: "shared-view-id", representation: "traces" });
    } finally { act(() => root.unmount()); }
  });

  it("keeps the plugin and mount-time launch across tile, toolbar and selection changes", () => {
    bundle();
    let seen: any;
    const mount = vi.fn(), unmount = vi.fn();
    const Wrapped = withHostChrome(((props: any) => {
      seen = props;
      useEffect(() => { mount(); return unmount; }, []);
      return null;
    }) as never);
    const root = createRoot(document.createElement("div"));
    const navigate = vi.fn();
    try {
      act(() => root.render(<Wrapped {...base} viewMode="trace" setViewMode={navigate} />));
      const launch = seen.initialView, callback = seen.onViewChange;
      expect(launch).toEqual({ representation: "traces" });
      act(() => root.render(<Wrapped {...base} viewMode="atlas" setViewMode={navigate} toolbarHost={document.createElement("div")} selectedId="REQ-1" />));
      expect(seen.representation).toBe("map");
      expect(seen.initialView).toBe(launch);
      expect(seen.onViewChange).toBe(callback);
      act(() => seen.onViewChange({ viewId: null, representation: "traces" }));
      expect(navigate).toHaveBeenLastCalledWith("trace");
      act(() => root.render(<Wrapped {...base} viewMode="trace" setViewMode={navigate} />));
      expect(seen.representation).toBe("traces");
      act(() => seen.onViewChange({ viewId: null, representation: "map" }));
      expect(navigate).toHaveBeenLastCalledWith("atlas");
      expect(mount).toHaveBeenCalledTimes(1);
      expect(unmount).not.toHaveBeenCalled();
    } finally { act(() => root.unmount()); }
  });

  it("resolves a catalogue view ID and remounts only when a new prepared view is needed", async () => {
    bundle();
    const loadPrepared = vi.fn(async (_signal?: AbortSignal) => ({ projectId: "project-a", fixtures: [
      { validation: { view: { id: "wrong-project", projectId: "other", traces: {} } } },
      { validation: { view: { id: "plain", projectId: "project-a", traces: null } } },
      { validation: { view: { id: "scenario-investigation", projectId: "project-a", traces: {} } } },
    ] }));
    window.__specEditor = { atlas: { loadPrepared } } as never;
    let seen: any;
    const mount = vi.fn();
    const Wrapped = withHostChrome(((props: any) => {
      seen = props;
      useEffect(() => { mount(); }, []);
      return null;
    }) as never);
    const root = createRoot(document.createElement("div"));
    try {
      await act(async () => root.render(<Wrapped {...base} viewMode="atlas" />));
      expect(seen.initialView).toEqual({});
      await act(async () => root.render(<Wrapped {...base} viewMode="trace" />));
      expect(seen.initialView).toEqual({ viewId: "scenario-investigation", representation: "traces" });
      act(() => seen.onViewChange({ viewId: "scenario-investigation", representation: "traces" }));
      act(() => root.render(<Wrapped {...base} viewMode="atlas" />));
      act(() => root.render(<Wrapped {...base} viewMode="trace" />));
      expect(mount).toHaveBeenCalledTimes(2);
      expect(loadPrepared).toHaveBeenCalledTimes(1);
      act(() => seen.onViewChange({ viewId: null, representation: "map" }));
      act(() => root.render(<Wrapped {...base} viewMode="atlas" />));
      act(() => root.render(<Wrapped {...base} viewMode="trace" />));
      expect(mount).toHaveBeenCalledTimes(3);
    } finally { act(() => root.unmount()); }
    expect(loadPrepared.mock.calls[0][0]?.aborted).toBe(true);
  });

  it("shows one dismissible notice on older bundles without unsupported options", () => {
    bundle("0.1.0");
    let seen: any;
    const Wrapped = withHostChrome(((props: any) => { seen = props; return null; }) as never);
    const root = createRoot(document.createElement("div")), toolbarHost = document.createElement("div");
    try {
      act(() => root.render(<Wrapped {...base} viewMode="trace" toolbarHost={toolbarHost} />));
      expect(seen.initialView).toBeUndefined();
      expect(seen.representation).toBeUndefined();
      expect(seen.onViewChange).toBeUndefined();
      expect(toolbarHost.querySelectorAll('[data-testid="atlas-traces-notice"]')).toHaveLength(1);
      act(() => (toolbarHost.querySelector("button") as HTMLButtonElement).click());
      expect(toolbarHost.textContent).toBe("Edit");
      act(() => root.render(<Wrapped {...base} viewMode="atlas" toolbarHost={toolbarHost} />));
      act(() => root.render(<Wrapped {...base} viewMode="trace" toolbarHost={toolbarHost} />));
      expect(toolbarHost.textContent).toBe("Edit");
    } finally { act(() => root.unmount()); }
  });
});
