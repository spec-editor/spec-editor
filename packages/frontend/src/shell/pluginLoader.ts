"use client";

/**
 * shell/pluginLoader.ts — on app start, ask the MCP server what plugins it
 * has (`GET <mcp base>/capabilities`), fetch each one's UI manifest, inject
 * its stylesheet(s), and `import()` its entry module — awaiting the
 * module's default export, `register(shell)`. A plugin that fails to load
 * (network error, bad manifest, `register` throwing) never blocks the OSS
 * shell: the failure is logged and surfaced as a small, dismissible,
 * non-blocking notice (see `usePluginLoadNotices`) — the shell renders
 * whatever sections did register.
 *
 * Dev hook: set `window.__SPEC_EDITOR_PLUGIN_MANIFESTS__` to an array of
 * absolute manifest URLs *before* the shell bootstraps, to point the
 * loader at a manifest server other than the MCP server's own
 * `/capabilities` — e.g. a plugin's own built UI output directory served
 * by a throwaway `python3 -m http.server`, for exercising the Pro path
 * before the backend agent's `/capabilities`/manifest serving lands.
 * Documented here as exactly that: a manual override for local testing,
 * never read by production code paths otherwise.
 */
import { useEffect, useState } from "react";
import { getMcpBaseUrl } from "@/mcp/McpClient";
import { addPluginLoadNotice } from "./PluginLoadNotice";
import { getAllViews, getRegisteredSections } from "./registry";
import { setRegisteringPlugin, validateRegistrations, type SlotProblem } from "./slotValidation";
import type { ShellGlobal } from "./shellGlobal";

export interface PluginManifest {
  name: string;
  version: string;
  entry: string;
  styles?: string[];
  sections?: Array<{ id: string; label: string; order: number }>;
  requires_core?: string;
}

interface CapabilitiesPlugin {
  name: string;
  version: string;
  features?: string[];
  ui?: { manifest_url: string };
}

interface CapabilitiesResponse {
  core?: { version: string };
  plugins?: CapabilitiesPlugin[];
}

export interface PluginLoadResult {
  manifestUrl: string;
  manifest?: PluginManifest;
  error?: string;
}

declare global {
  interface Window {
    __SPEC_EDITOR_PLUGIN_MANIFESTS__?: string[];
  }
}

/** Absolute manifest URLs to fetch — the dev override if set, else derived
 * from `/capabilities`. Returns `[]` when neither is available (VSCode/
 * JetBrains webview, where `getMcpBaseUrl()` is `null` and there's no dev
 * override — Pro isn't loadable there yet, same as other Pro-only UI).
 *
 * Any ARRAY (including `[]`) set for the override is authoritative and
 * skips `/capabilities` entirely — an explicit `[]` is how a manual
 * "prove the OSS shell alone" check forces zero plugins even against a
 * real MCP server that DOES report one (e.g. this repo's own plugin, used
 * for internal development) — only `undefined` (never set) falls through
 * to the real discovery call. */
async function resolveManifestUrls(): Promise<string[]> {
  if (typeof window === "undefined") return [];
  const override = window.__SPEC_EDITOR_PLUGIN_MANIFESTS__;
  if (Array.isArray(override)) return override;

  const base = getMcpBaseUrl();
  if (!base) return [];

  let caps: CapabilitiesResponse;
  try {
    const res = await fetch(`${base}/capabilities`);
    if (!res.ok) return [];
    caps = await res.json();
  } catch {
    return [];
  }

  return (caps.plugins ?? [])
    .filter((p): p is CapabilitiesPlugin & { ui: { manifest_url: string } } => !!p.ui?.manifest_url)
    .map((p) => absoluteUrlFromBase(base, p.ui.manifest_url));
}

/** True when `value` already has a URL scheme of its own (`http:`,
 * `data:`, ...) — vs. a bare path that needs resolving against some base.
 * Deliberately not limited to `http(s):`: a manifest's `entry` may
 * legitimately be a `data:` URL in tests, and treating any other-scheme
 * value as "relative" would mangle it (e.g. prefixing an origin onto a
 * `data:` URL, which is nonsensical). */
function isAbsoluteUrl(value: string): boolean {
  try {
    // eslint-disable-next-line no-new
    new URL(value);
    return true;
  } catch {
    return false;
  }
}

/** Join a (possibly page-relative, e.g. nginx's `/api`) MCP base with a
 * root-relative path, then normalize the result to a fetchable absolute
 * URL against the current page's origin. Already-absolute `path`s pass
 * through unchanged. */
function absoluteUrlFromBase(base: string, path: string): string {
  if (isAbsoluteUrl(path)) return path;
  const joined = base.replace(/\/$/, "") + (path.startsWith("/") ? path : `/${path}`);
  if (isAbsoluteUrl(joined)) return joined;
  if (typeof window === "undefined") return joined;
  return new URL(joined, window.location.href).toString();
}

/** Resolve a manifest's own `entry`/`styles` path against the ORIGIN the
 * manifest itself was fetched from — not against `getMcpBaseUrl()` — so
 * the dev-hook case (manifest served from a throwaway `http.server` on a
 * different port than the real MCP server) resolves its static files from
 * that same throwaway server rather than the real one. */
function resolveFromManifestOrigin(manifestUrl: string, path: string): string {
  if (isAbsoluteUrl(path)) return path;
  const origin = new URL(manifestUrl).origin;
  return origin + (path.startsWith("/") ? path : `/${path}`);
}

const injectedStylesheets = new Set<string>();

function injectStylesheet(href: string): void {
  if (injectedStylesheets.has(href)) return;
  injectedStylesheets.add(href);
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = href;
  link.dataset.specEditorPlugin = "true";
  document.head.appendChild(link);
}

/** Load every plugin the server reports, registering each against `shell`.
 * Safe to call once per app session (typically from `_app.tsx`'s mount
 * effect); returns per-plugin results for logging/notices. Never throws —
 * a single plugin's failure is captured in its own result entry. */
export async function loadPlugins(shell: ShellGlobal): Promise<PluginLoadResult[]> {
  const manifestUrls = await resolveManifestUrls();
  const results: PluginLoadResult[] = [];

  for (const manifestUrl of manifestUrls) {
    try {
      const res = await fetch(manifestUrl);
      if (!res.ok) throw new Error(`HTTP ${res.status} fetching ${manifestUrl}`);
      const manifest: PluginManifest = await res.json();

      for (const styleHref of manifest.styles ?? []) {
        injectStylesheet(resolveFromManifestOrigin(manifestUrl, styleHref));
      }

      const entryUrl = resolveFromManifestOrigin(manifestUrl, manifest.entry);
      // `webpackIgnore` — Next's bundler must not try to statically resolve
      // this at build time; the URL only exists at runtime, served by the
      // MCP server (or, in dev, the throwaway manifest server above).
      const mod: unknown = await import(/* webpackIgnore: true */ entryUrl);
      const register = (mod as { default?: unknown })?.default;
      if (typeof register !== "function") {
        throw new Error(`plugin "${manifest.name}" entry has no default export register(shell)`);
      }
      // Attribute whatever this bundle registers to it by name, so a
      // problem found below can say whose registration it was.
      setRegisteringPlugin(manifest.name);
      try {
        await (register as (shell: ShellGlobal) => unknown)(shell);
      } finally {
        setRegisteringPlugin(null);
      }
      results.push({ manifestUrl, manifest });
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e);
      results.push({ manifestUrl, error: message });
      // eslint-disable-next-line no-console
      console.error(`[spec-editor] Pro UI failed to load (${manifestUrl}): ${message}`);
    }
  }

  // Judge every registration only now, with the set of declared views
  // finally complete. Doing it per-plugin would reject correct code: a
  // bundle may register tools for a view another bundle declares, and the
  // load order between them is not something either one controls.
  const problems = validateRegistrations({
    knownViewIds: getAllViews().map((v) => v.view.id),
    registeredSectionIds: getRegisteredSections().map((s) => s.id),
    manifests: results
      .map((r) => r.manifest)
      .filter((m): m is PluginManifest => !!m)
      .map((m) => ({ name: m.name, sections: m.sections })),
  });

  for (const problem of problems) {
    // eslint-disable-next-line no-console
    console.error(`[spec-editor] plugin UI: ${problem.message}`);
    addPluginLoadNotice(problem.message);
  }
  pluginsState.slotProblems = problems;

  return results;
}

// ── Loader status contract (fix for the "unregistered view reset to
// diagram" defect) ──────────────────────────────────────────────────────

/**
 * The shape of `window.__specEditor.plugins` (see `shellGlobal.ts`'s
 * `ShellGlobal.plugins`, which is literally this module's `pluginsState`
 * singleton) — how `pages/index.tsx` and the e2e suites know whether the
 * async plugin load has settled yet. `status` starts `"loading"` and
 * flips to `"ready"` exactly once, when every plugin's load attempt
 * (success or failure — see `loadPlugins`) has completed; `ready` is the
 * promise counterpart of that same transition, for a component to
 * `.then()` off instead of polling `status`. `results` mirrors the
 * `PluginLoadResult[]` the load settled with (`[]` while still loading).
 */
export interface PluginsState {
  status: "loading" | "ready";
  /** Resolves once, the moment `status` flips to `"ready"`. Never rejects
   * — a plugin's own failure is recorded in `results`, not a rejection
   * here (mirrors `loadPlugins` itself never throwing). */
  ready: Promise<void>;
  results: PluginLoadResult[];
  /** Registrations that cannot render — view tools aimed at a view nobody
   * declared, a view id claimed twice, a manifest and its bundle
   * disagreeing. Empty while loading, and empty afterwards when everything
   * registered has somewhere to go. Each one is also raised as a
   * dismissible notice; this field is for reading them without scraping
   * the DOM. See `slotValidation.ts`. */
  slotProblems: SlotProblem[];
}

let resolvePluginsReady: () => void = () => {};
const pluginsReadyPromise = new Promise<void>((resolve) => {
  resolvePluginsReady = resolve;
});

/**
 * Created synchronously at module scope — i.e. evaluated (by ordinary ES
 * module import order) before `pages/_app.tsx`'s own top-level
 * `installShellGlobal()` call runs, and therefore before ANY component's
 * first render — so `window.__specEditor.plugins` is always a
 * well-formed `{status: "loading", ...}` object, never `undefined`, no
 * matter how early a component or an e2e test reads it. Same timing
 * guarantee `shell/specSection.ts`'s doc comment describes for section
 * registration.
 */
export const pluginsState: PluginsState = {
  status: "loading",
  ready: pluginsReadyPromise,
  results: [],
  slotProblems: [],
};

let started: Promise<PluginLoadResult[]> | null = null;

/**
 * Kick off plugin discovery + load (`loadPlugins`, above), updating
 * `pluginsState` in place as it completes. Idempotent across repeat calls
 * within the same module lifetime (e.g. React Strict Mode's dev-only
 * double-invoked mount effect in `_app.tsx`) — a call made while a load
 * is already in flight, or already settled, returns that SAME
 * promise/result rather than fetching everything twice.
 */
export function startPluginLoad(shell: ShellGlobal): Promise<PluginLoadResult[]> {
  if (!started) {
    started = loadPlugins(shell).then((results) => {
      pluginsState.results = results;
      pluginsState.status = "ready";
      resolvePluginsReady();
      return results;
    });
  }
  return started;
}

/**
 * True once `pluginsState.status === "ready"` — the reactive read
 * `pages/index.tsx` uses to know when it's safe to stop showing a
 * `view-pending` placeholder for a requested-but-not-yet-registered view
 * and, if the view is STILL missing at that point, surface the
 * non-blocking "not available" notice and fall back for real (see that
 * file's own doc comment on the fix). Subscribes to `pluginsState.ready`
 * rather than polling — no timers, no fixed delay.
 */
export function usePluginsReady(): boolean {
  const [ready, setReady] = useState(() => pluginsState.status === "ready");
  useEffect(() => {
    if (pluginsState.status === "ready") {
      setReady(true);
      return;
    }
    let cancelled = false;
    pluginsState.ready.then(() => {
      if (!cancelled) setReady(true);
    });
    return () => {
      cancelled = true;
    };
  }, []);
  return ready;
}
