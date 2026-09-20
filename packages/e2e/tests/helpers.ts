import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { test, type Page } from "@playwright/test";
import type { Film } from "@spec-editor/e2e-kit";

/**
 * Shared helpers for both `tests/*.spec.ts` (checks) and `demos/*.spec.ts`
 * (the same flows, filmed). Mirrors the shape of
 * `tests/test_e2e_views.py`/AgentsPodium's `apps/account/e2e/tests/helpers.ts`:
 * a small module of pure/async helpers imported by every spec, no shared
 * mutable state.
 */

const here = path.dirname(fileURLToPath(import.meta.url));
const PORTS_PATH = path.join(here, "..", ".fixture", "ports.json");

export type ViewMode =
  | "diagram"
  | "trace"
  | "timeline"
  | "incident"
  | "observability"
  | "pipeline"
  | "agents"
  | "runs"
  | "prompts"
  | "beforeafter";

export interface Ports {
  mcpPort: number;
  frontendPort: number;
  /** S13's SDK demo static server (served from the plugin's own
   * `sdk-web/demo/index.html` + its built `dist/`) — only present in
   * the plugin suite's own `.fixture/ports.json` (its own
   * `global-setup.ts`'s `SDK_STATIC_SERVER`); absent from this OSS
   * suite's, since S13 (the only scenario that needs it) is
   * plugin-only. */
  sdkPort?: number;
  baseUrl: string;
  mcpPid: number;
  frontendPid: number;
  sdkPid?: number;
  projectDir: string;
}

/** Read once per call — cheap, and always reflects the current run's
 * `global-setup.ts` output rather than a stale module-level cache. */
export function readPorts(): Ports {
  if (!fs.existsSync(PORTS_PATH)) {
    throw new Error(
      `${PORTS_PATH} not found — global-setup.ts hasn't run (or failed). ` +
        "Run through playwright, not this file directly.",
    );
  }
  return JSON.parse(fs.readFileSync(PORTS_PATH, "utf8")) as Ports;
}

/**
 * Selects `view` the same way `tests/test_e2e_views.py` does (see its
 * module docstring): give the page `window.__SPEC_EDITOR_MCP_PORT__` via an
 * init script *before* the first navigation (`src/mcp/McpClient.ts` reads
 * it once, so it has to exist before the app's first render), write
 * `specEditor.viewMode` to `localStorage`, and reload with
 * `waitUntil: "load"` — never `"networkidle"`, since the app's SSE
 * connection to `/events` keeps the network perpetually busy and that
 * wait condition would simply time out.
 *
 * Navigates to the app's base URL first if the page hasn't gotten there
 * yet (idempotent — safe to call once per test, or again to switch views
 * mid-test, e.g. S2's "switch to timeline").
 *
 * Every reload restarts `shell/pluginLoader.ts`'s async plugin load from
 * scratch — a Pro-owned `view` (anything but the OSS shell's own
 * "diagram"/"trace") only registers once that settles. This waits for
 * `window.__specEditor.plugins.status === "ready"` (the loader's own
 * status contract — see `shell/pluginLoader.ts`'s `PluginsState`) before
 * checking for the view's testid, rather than relying on that locator's
 * own timeout to paper over the race: a view id that a Pro bundle never
 * registers at all (a typo, or a Pro bundle that genuinely failed to
 * load) now fails here with a clear "the loader never reported ready" or
 * "ready, but the testid never showed" distinction instead of just
 * timing out on the OSS shell's default Diagram view still being what's
 * on screen.
 */
export async function openView(page: Page, view: ViewMode): Promise<void> {
  const ports = readPorts();
  if (!page.url().startsWith(ports.baseUrl)) {
    await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${ports.mcpPort};`);
    await page.goto(ports.baseUrl, { waitUntil: "load" });
  }
  // `next dev` can still be settling when this runs — its very first served
  // page can be mid-compile and issue its own reload once ready (an
  // `evaluate` racing that fails with "Execution context was destroyed"),
  // and under the sustained load of a long demo run its Fast Refresh
  // overlay has been observed to wedge itself into a "missing required
  // error components, refreshing..." loop for a few seconds. Neither is a
  // bug in the app under test, so the whole
  // localStorage-write/reload/wait-for-testid sequence is retried — a
  // fresh `reload()` is what clears the wedged state — rather than failing
  // the test on a dev-server hiccup.
  let lastError: unknown;
  for (let attempt = 1; attempt <= 4; attempt++) {
    try {
      await page.evaluate((v) => window.localStorage.setItem("specEditor.viewMode", v), view);
      await page.reload({ waitUntil: "load" });
      await page.waitForFunction(
        () => (window as unknown as { __specEditor?: { plugins?: { status?: string } } }).__specEditor?.plugins
          ?.status === "ready",
        undefined,
        { timeout: 15_000 },
      );
      await page.locator(`[data-testid="view-${view}"]`).first().waitFor({ state: "visible", timeout: 15_000 });
      return;
    } catch (e) {
      lastError = e;
      await page.waitForTimeout(500);
    }
  }
  throw lastError;
}

/**
 * S13's SDK demo page URL (served from the plugin's own
 * `sdk-web/demo/index.html`, served by its own `global-setup.ts`'s SDK
 * static server on its own origin — a real product
 * embedding the SDK would be served from somewhere other than
 * spec-editor's own frontend too). `query` becomes the page's `?endpoint=
 * &token=...` — see `demo/index.html`'s own script tag for the params it
 * reads. The server maps `/` to `demo/index.html` directly (see
 * `demo/stub-server.mjs`'s `serveStatic`), so no path is needed here.
 */
export function sdkDemoUrl(query: Record<string, string>): string {
  const ports = readPorts();
  const qs = new URLSearchParams(query).toString();
  return `http://127.0.0.1:${ports.sdkPort}/${qs ? `?${qs}` : ""}`;
}

/**
 * Selects `id` via the left-hand `ElementTree` sidebar (persistent across
 * every view — `components/ElementTree.tsx`): types into the "Filter
 * elements..." search box, then clicks the matching `.element-item`.
 *
 * The search narrows `.aspect-header`s down to the ones with a match, but
 * doesn't force them open — an aspect group only renders its items while
 * `expanded` (only the very first aspect loaded is expanded by default).
 * After filtering, there's exactly one remaining header when `id` is
 * specific enough (an element id always is), so it's safe to click it
 * unconditionally-once if the item isn't visible yet.
 */
export async function selectFromElementTree(page: Page, id: string): Promise<void> {
  await page.locator(".tree-search input").fill(id);
  const item = page.locator(".element-item", { hasText: id });
  const alreadyVisible = await item.first().isVisible().catch(() => false);
  if (!alreadyVisible) {
    await page.locator(".aspect-header").first().click();
  }
  await item.first().waitFor({ state: "visible", timeout: 10_000 });
  await item.first().click();
}

function slugify(name: string): string {
  return name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

/**
 * One documented step: screenshot into this test's own `outputDir` (which
 * already lives under the run's folder — see `playwright.config.ts`'s
 * `outputDir`), attached to the Playwright report, and — only when a
 * `film` is passed (i.e. we're in the `demo` project) — narrated as a
 * `Film.chapter`.
 */
export async function step(
  page: Page,
  film: Film | null,
  name: string,
  opts: { description?: string; hold?: number } = {},
): Promise<void> {
  const info = test.info();
  const file = path.join(info.outputDir, `${slugify(name)}.png`);
  await fs.promises.mkdir(info.outputDir, { recursive: true });
  await page.screenshot({ path: file });
  await info.attach(slugify(name), { path: file, contentType: "image/png" });
  if (film) {
    await film.chapter(name, { description: opts.description, hold: opts.hold });
  }
}
