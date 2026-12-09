/**
 * proLoader.ts — `require()`s a delivery plugin's VS Code contribution bundle
 * from disk and calls its `activate(api)`, never throwing: every failure
 * mode (missing file, bad export, `requiresCore` unmet, `activate()`
 * throwing) becomes a `{ok: false, reason}` for the caller to log/warn
 * with, exactly once, instead of crashing extension activation.
 *
 * No `vscode` import at all (not even type-only) — `ProModule`/
 * `ProHostApi` are both typed as `unknown` from this module's point of
 * view, since all this module actually does is `existsSync` + `require`
 * + shape-check + call. That keeps it bundleable standalone with esbuild
 * and testable with plain `node --test` (no Extension Host needed), same
 * as `opsTree.ts`/`blobDocuments.ts` — see `src/test/proLoader.node.test.js`
 * and the `test-unit` npm script. Callers (`extension.ts`) still get the
 * real `ProHostApi`/`ProModule` types via the exported generics below.
 */
import type { ProContribution, ProHostApi, ProModule } from "./proHostApi";

export interface ProLoaderDeps {
  existsSync(path: string): boolean;
  /** Defaults to Node's own `require` — injectable so tests can hand a
   * fake module without touching the real filesystem. */
  requireFn(path: string): unknown;
}

export type ProLoadResult =
  | { ok: true; module: ProModule; contribution: ProContribution | void }
  | { ok: false; reason: string };

/** `">=X.Y.Z"` (the only shape `requiresCore`/manifests use anywhere in
 * this codebase — see `docs/PLUGINS.md`'s manifest contract) against a
 * `"X.Y.Z"`-ish current version. Unknown formats on either side never
 * block loading (`true`) — this is a floor check, not a strict gate; a
 * version string this loose parse can't make sense of is treated the
 * same as "no requirement". */
export function satisfiesMinVersion(current: string, requirement: string): boolean {
  const reqMatch = requirement.match(/^>=\s*(\d+)\.(\d+)\.(\d+)/);
  if (!reqMatch) return true;
  const curMatch = current.match(/^(\d+)\.(\d+)\.(\d+)/);
  if (!curMatch) return true;
  const req = [Number(reqMatch[1]), Number(reqMatch[2]), Number(reqMatch[3])];
  const cur = [Number(curMatch[1]), Number(curMatch[2]), Number(curMatch[3])];
  for (let i = 0; i < 3; i++) {
    if (cur[i] > req[i]) return true;
    if (cur[i] < req[i]) return false;
  }
  return true;
}

function looksLikeProModule(value: unknown): value is ProModule {
  return !!value && typeof (value as { activate?: unknown }).activate === "function";
}

/**
 * Load a plugin contribution from `entryPath` and activate it against `api`.
 * `coreVersion` is this extension's own MCP-reported core version
 * (`GET /capabilities`'s `core.version`), checked against the module's
 * own `requiresCore` (if it declares one) before `activate()` is called.
 */
export function loadProModule(
  entryPath: string,
  api: ProHostApi,
  coreVersion: string,
  deps: ProLoaderDeps = { existsSync: (p) => require("fs").existsSync(p), requireFn: (p) => require(p) },
): ProLoadResult {
  if (!deps.existsSync(entryPath)) {
    return { ok: false, reason: `plugin module not found on disk: ${entryPath}` };
  }

  let mod: unknown;
  try {
    mod = deps.requireFn(entryPath);
  } catch (e) {
    const message = e instanceof Error ? e.message : String(e);
    return { ok: false, reason: `plugin module failed to load: ${message}` };
  }

  if (!looksLikeProModule(mod)) {
    return { ok: false, reason: `plugin module at ${entryPath} has no activate(api) export` };
  }

  if (mod.requiresCore && !satisfiesMinVersion(coreVersion, mod.requiresCore)) {
    return {
      ok: false,
      reason: `plugin module requires core ${mod.requiresCore}, current core is ${coreVersion}`,
    };
  }

  try {
    const contribution = mod.activate(api);
    return { ok: true, module: mod, contribution };
  } catch (e) {
    const message = e instanceof Error ? e.message : String(e);
    return { ok: false, reason: `plugin module activate() threw: ${message}` };
  }
}
