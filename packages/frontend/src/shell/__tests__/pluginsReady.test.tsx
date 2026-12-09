// @vitest-environment jsdom

/**
 * Unit test for the pending-view logic's core mechanism: `usePluginsReady()`
 * must start `false` while `shell/pluginLoader.ts`'s async load is still in
 * flight, and flip to `true` — reactively, no polling — once `startPluginLoad`
 * settles. This is what lets `pages/index.tsx` know when it's safe to stop
 * showing the `view-pending` placeholder and, if a requested view is STILL
 * nowhere in the registry by then, fall back for real instead of guessing a
 * fixed delay (the pre-fix bug: resetting an unregistered view to "diagram"
 * before a plugin bundle had any chance to register it).
 *
 * Kept in its own file (rather than folded into `pluginLoader.test.ts`) since
 * `pluginsState`/`startPluginLoad`'s "start exactly once" guard is module-level
 * singleton state — one assertion of the full "loading" -> "ready" transition
 * per module instance is what this is testing, and vitest gives each test
 * FILE (not each `it()`) a fresh module registry by default.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { pluginsState, startPluginLoad, usePluginsReady } from "../pluginLoader";
import type { ShellGlobal } from "../shellGlobal";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function fakeShell(): ShellGlobal {
  return {} as ShellGlobal;
}

function jsonResponse(body: unknown): Response {
  return { ok: true, status: 200, json: async () => body } as Response;
}

const roots: Root[] = [];
const containers: HTMLDivElement[] = [];

afterEach(() => {
  for (const root of roots.splice(0)) {
    act(() => {
      root.unmount();
    });
  }
  for (const container of containers.splice(0)) {
    container.remove();
  }
  vi.unstubAllGlobals();
  delete (window as { __SPEC_EDITOR_PLUGIN_MANIFESTS__?: string[] }).__SPEC_EDITOR_PLUGIN_MANIFESTS__;
});

/** Mounts `hook()` once and returns a live getter for its latest render's
 * return value — unlike `registry.test.tsx`'s own `renderHookOnce` (which
 * only needs the FIRST render's snapshot), this test needs to observe a
 * value that changes on a LATER render, triggered by a store update made
 * after mount. */
function renderHook<T>(hook: () => T): () => T {
  let captured: T;
  function Harness() {
    captured = hook();
    return null;
  }
  const container = document.createElement("div");
  document.body.appendChild(container);
  containers.push(container);
  const root = createRoot(container);
  roots.push(root);
  act(() => {
    root.render(<Harness />);
  });
  return () => captured;
}

describe("usePluginsReady / startPluginLoad", () => {
  it("starts false while loading is in flight, and flips to true once startPluginLoad settles", async () => {
    // No dev override, no plugins reported — resolves quickly with [].
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse({ core: { version: "1.4.0" }, plugins: [] })));
    window.__SPEC_EDITOR_PLUGIN_MANIFESTS__ = [];

    expect(pluginsState.status).toBe("loading");

    const getReady = renderHook(() => usePluginsReady());
    expect(getReady()).toBe(false);

    await act(async () => {
      await startPluginLoad(fakeShell());
      // Flush the microtask `usePluginsReady`'s own `.then()` (chained off
      // the SAME `pluginsState.ready` promise `startPluginLoad` just
      // resolved) needs to run its `setReady(true)`.
      await Promise.resolve();
    });

    expect(pluginsState.status).toBe("ready");
    expect(pluginsState.results).toEqual([]);
    expect(getReady()).toBe(true);
  });

  it("a component mounted AFTER loading has already settled reads 'ready' immediately, no placeholder flash", () => {
    // The previous test already drove `pluginsState.status` to "ready" —
    // module state persists across `it()`s within this one test file
    // (matches `startPluginLoad`'s own "exactly once per module lifetime"
    // contract), so this exercises `usePluginsReady`'s OTHER branch: the
    // `useState` initializer reading an already-settled status directly,
    // never touching the `.then()` path at all.
    expect(pluginsState.status).toBe("ready");
    const getReady = renderHook(() => usePluginsReady());
    expect(getReady()).toBe(true);
  });
});
