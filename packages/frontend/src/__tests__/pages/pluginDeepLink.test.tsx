// @vitest-environment jsdom
/** @implements REQ-200 — a named Atlas URL must finish resolving after plugin registration. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import Home from "@/pages/index";
import { registerView } from "@/shell/registry";
import { registerSpecSection } from "@/shell/specSection";
import { pluginsState, startPluginLoad } from "@/shell/pluginLoader";
import type { ShellGlobal } from "@/shell/shellGlobal";

const { mcp } = vi.hoisted(() => ({
  mcp: {
    initialize: vi.fn(async () => ({})),
    callToolJson: vi.fn(async () => ({ aspects: [], elements: [], questions: [] })),
    listTools: vi.fn(async () => []),
  },
}));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => {} }));
vi.mock("@/components/sidebar/Sidebar", () => ({ Sidebar: () => null }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
registerSpecSection();

let container: HTMLDivElement;
let root: Root;
beforeEach(() => {
  vi.stubGlobal("matchMedia", vi.fn(() => ({
    matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn(),
  })));
  localStorage.clear();
  window.history.replaceState({}, "", "/?time=design&media=image&view=atlas&window=24h");
  container = document.createElement("div");
  document.body.appendChild(container);
});
afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  delete window.__SPEC_EDITOR_PLUGIN_MANIFESTS__;
  vi.unstubAllGlobals();
});

it("opens the named view when plugins settle after the page mounts", async () => {
  expect(pluginsState.status).toBe("loading");
  await act(async () => {
    root = createRoot(container);
    root.render(<Home />);
  });
  expect(container.querySelector('[data-testid="canvas"]')).toBeNull();
  expect(new URLSearchParams(location.search).get("view")).toBe("atlas");

  await act(async () => {
    registerView({ sectionId: "spec", view: {
      id: "atlas", label: "Model", tip: "", timeAxis: "design", mediaAxis: "image",
      ownInspector: true, component: () => <div data-testid="canvas">Atlas canvas</div>,
    } });
    window.__SPEC_EDITOR_PLUGIN_MANIFESTS__ = [];
    await startPluginLoad({} as ShellGlobal);
  });
  expect(pluginsState.status).toBe("ready");
  expect(container.querySelector('[data-testid="canvas"]')).not.toBeNull();
  expect(new URLSearchParams(location.search).get("view")).toBe("atlas");
});
