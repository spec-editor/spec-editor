import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { test, type Page } from "@playwright/test";
import type { Film } from "@spec-editor/e2e-kit";
import { currentStand } from "../stand.js";

/**
 * Shared helpers for both `tests/*.spec.ts` (checks) and `demos/*.spec.ts`
 * (the same flows, filmed). Mirrors the shape of
 * `tests/test_e2e_views.py`/AgentsPodium's `apps/account/e2e/tests/helpers.ts`:
 * a small module of pure/async helpers imported by every spec, no shared
 * mutable state.
 */

const here = path.dirname(fileURLToPath(import.meta.url));
const UI_PRESENTATION_PATH = path.join(
  here,
  "..",
  "..",
  "frontend",
  "src",
  "config",
  "ui-presentation.json",
);

/**
 * A caption the web UI renders, read from the same declarative presentation
 * config the views read (REQ-055's single interface language). A spec that
 * clicks a button by its visible name goes through this instead of repeating
 * the caption, so retitling a control — or switching the interface language —
 * is one edit in `config/ui-presentation.json` and not a scavenger hunt
 * through the scenarios.
 */
export function uiLabel(key: string): string {
  const config = JSON.parse(fs.readFileSync(UI_PRESENTATION_PATH, "utf8")) as {
    strings: Record<string, string>;
  };
  const label = config.strings[key];
  if (!label) {
    throw new Error(`ui-presentation.json has no string "${key}"`);
  }
  return label;
}

export type ViewMode = "diagram" | "report" | "trace" | "overview" | "editor" | "lifecycle" | "board" | "inbox";

export interface Ports {
  mcpPort: number;
  frontendPort: number;
  baseUrl: string;
  projectDir: string;
}

/** The ports and project of this worker's own stand (REQ-220) — taken from
 * the `stand` worker fixture, never from a file shared between workers. */
export function readPorts(): Ports {
  const { mcpPort, frontendPort, baseUrl, projectDir } = currentStand();
  return { mcpPort, frontendPort, baseUrl, projectDir };
}

/**
 * Page-address axes (`?time=&media=`, WID-012) each view is opened with, and
 * the root that address renders. The delivery board is the design × dynamic
 * tab «Delivery» (WID-084), so `openView` clicks that tab for `board`; the
 * global Inbox sits in run × text and is reached from the Time-axis «Inbox» tab
 * (CON-103, CON-104, COM-510), so `openView` clicks it for `inbox`.
 */
const VIEWS: Record<ViewMode, { time: string; media: string; root: string; view?: string }> = {
  diagram: { time: "design", media: "text", root: '[data-testid="view-diagram"]' },
  // The trace report table (WID-116) moved out of design × image to design × text.
  report: { time: "design", media: "text", root: '[data-testid="view-text-report"]', view: "report" },
  // The graph views share design × image, and that pair alone
  // reopens the tab last shown there, so each is named by `?view=`.
  trace: { time: "design", media: "image", root: '[data-testid="view-trace"]', view: "trace" },
  overview: { time: "design", media: "image", root: '[data-testid="view-overview"]', view: "overview" },
  editor: { time: "design", media: "image", root: '[data-testid="view-editor"]', view: "editor" },
  lifecycle: { time: "run", media: "image", root: '[data-testid="view-run-image"]' },
  board: { time: "design", media: "dynamic", root: '[data-testid="delivery-board"]' },
  inbox: { time: "run", media: "text", root: '[data-testid="view-inbox"]' },
};

/** A failed open must reject within this long. */
export const OPEN_VIEW_TIMEOUT_MS = 20_000;

/**
 * Opens `view` through the two axes of the page address
 * (`?time=…&media=…`, WID-012; `element` adds `?element=` to select one) and
 * waits for the root of the view that address renders. Gives the page
 * `window.__SPEC_EDITOR_MCP_PORT__` via an init script before the first
 * navigation. Rejects within 20 s with a message naming the address and the
 * awaited element.
 *
 * @implements REQ-081
 * @implements REQ-135
 */
export async function openView(
  page: Page,
  view: ViewMode,
  opts: { baseUrl?: string; element?: string } = {},
): Promise<void> {
  const ports = readPorts();
  const { time, media, view: viewId } = VIEWS[view];
  // design × text with an element selected is the element card, never the diagram area (WID-079).
  const root = view === "diagram" && opts.element ? '[data-testid="element-design-text"]' : VIEWS[view].root;
  const query = new URLSearchParams({
    ...(opts.element ? { element: opts.element } : {}),
    ...(viewId ? { view: viewId } : {}),
    time,
    media,
  });
  const address = `${opts.baseUrl ?? ports.baseUrl}?${query.toString()}`;
  const deadline = Date.now() + OPEN_VIEW_TIMEOUT_MS;
  const left = () => Math.max(1, deadline - Date.now());
  try {
    await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${ports.mcpPort};`);
    await page.goto(address, { waitUntil: "load", timeout: OPEN_VIEW_TIMEOUT_MS });
    await page.waitForFunction(
      () => (window as unknown as { __specEditor?: { plugins?: { status?: string } } }).__specEditor?.plugins
        ?.status === "ready",
      undefined,
      { timeout: left() },
    );
    if (view === "inbox") {
      await page.locator('[data-spec-id="CON-103"]').first().click({ timeout: left() });
    }
    if (view === "board") {
      await page.getByRole("tab", { name: "Delivery" }).click({ timeout: left() });
    }
    await page.locator(root).first().waitFor({ state: "visible", timeout: left() });
  } catch (e) {
    throw new Error(`openView("${view}") failed: address ${address} never rendered ${root}: ${(e as Error).message}`);
  }
}

/**
 * Opens the Workspace by its own address (`?view=workspace[&tab=<tab>]`): its
 * axes (run × text) are shared with the Inbox, so `openView` cannot name it.
 *
 * @implements REQ-081
 */
export async function openWorkspace(page: Page, tab?: "stand" | "files" | "agents" | "remote"): Promise<void> {
  const ports = readPorts();
  const address = `${ports.baseUrl}?view=workspace${tab ? `&tab=${tab}` : ""}`;
  await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${ports.mcpPort};`);
  await page.goto(address, { waitUntil: "load", timeout: OPEN_VIEW_TIMEOUT_MS });
  await page.locator('[data-testid="view-workspace"]').first().waitFor({ state: "visible", timeout: OPEN_VIEW_TIMEOUT_MS });
}

/**
 * Every axis combination registered in the OSS shell (`shell/specSection.ts`)
 * — the plugin adds more (run-time, dynamic media) but this repo never
 * exercises those. `viewTestId` is the `[data-testid="view-<id>"]` the
 * matching `SectionView` renders (see `pages/index.tsx`/`shell/registry.ts`).
 *
 * @implements REQ-063
 */
export const OSS_ELEMENT_VIEW_AXES: Array<{ time: "design" | "run"; media: "text" | "image" | "dynamic"; viewTestId?: string }> = [
  { time: "design", media: "text", viewTestId: "element-design-text" },
  { time: "design", media: "image", viewTestId: "view-atlas" },
  { time: "design", media: "dynamic" },
  { time: "run", media: "text" },
  { time: "run", media: "image" },
  { time: "run", media: "dynamic" },
];

/**
 * Opens a view "by page address" (COM-510's `?element=&time=&media=&window=`)
 * — a direct `page.goto` with the observation window, since REQ-063's
 * acceptance is specifically that the view opens off the URL. Waits for `window.__specEditor.plugins.status === "ready"` (same
 * race `openView` guards against) and then for `viewTestId` to be visible.
 *
 * @implements REQ-063
 */
export async function openElementViewByUrl(
  page: Page,
  params: { elementId?: string; time: string; media: string; view?: string; window?: string; viewTestId?: string },
): Promise<void> {
  const ports = readPorts();
  await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${ports.mcpPort};`);
  // No elementId opens the whole-system view (WID-100's graph without an element).
  const qs = new URLSearchParams({
    ...(params.elementId ? { element: params.elementId } : {}),
    time: params.time,
    media: params.media,
    ...(params.view ? { view: params.view } : {}),
    window: params.window ?? "24h",
  });
  // The first hit of a run compiles the page in the dev server, so allow more than the default.
  await page.goto(`${ports.baseUrl}?${qs.toString()}`, { waitUntil: "load", timeout: 90_000 });
  await page.waitForFunction(
    () => (window as unknown as { __specEditor?: { plugins?: { status?: string } } }).__specEditor?.plugins
      ?.status === "ready",
    undefined,
    { timeout: 15_000 },
  );
  if (params.viewTestId) {
    await page.locator(`[data-testid="${params.viewTestId}"]`).first().waitFor({ state: "visible", timeout: 15_000 });
  }
}

/** Headers for every harness MCP call: carries the fixture project's key.
 *
 * @implements REQ-213
 */
export function mcpHeaders(): Record<string, string> {
  return {
    "Content-Type": "application/json",
    ...currentStand().headers,
  };
}

/** A screenshot's Inbox data must not depend on questions left by earlier specs. */
export async function stubInboxFeed(page: Page, feed: {
  open_count: number;
  open_count_owner: number;
  open_count_team: number;
  questions: Record<string, unknown>[];
}): Promise<void> {
  await page.route("**/mcp", async (route) => {
    const request = route.request().postDataJSON() as { id: unknown; params?: { name?: string } };
    if (request?.params?.name !== "inbox") return route.fallback();
    await route.fulfill({
      contentType: "application/json",
      json: { jsonrpc: "2.0", id: request.id, result: { content: [{ type: "text", text: JSON.stringify(feed) }] } },
    });
  });
}

/** Raw MCP JSON-RPC `tools/call` for fixture reads, writes and cleanup.
 * The transport sends the fixture identity regardless of the tool's arguments.
 * An explicit agentRole attributes fixture writes in the real journal.
 * Sent with node:http, not fetch: a large reply (the own model's
 * `list_all_elements`, REQ-284/285/286) closed by the server while undici's
 * parser is paused crashes the worker on `assert(!this.paused)`.
 *
 * @implements WID-080
 * @implements REQ-213
 * @implements REQ-286
 */
export async function mcpCallTool(mcpPort: number, name: string, args: Record<string, unknown>, options: { agentRole?: string } = {}): Promise<string> {
  const body = JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name, arguments: args } });
  const res = await new Promise<{ status: number; text: string }>((resolve, reject) => {
    const req = http.request(
      {
        host: "127.0.0.1",
        port: mcpPort,
        path: "/mcp",
        method: "POST",
        headers: { ...mcpHeaders(), ...(options.agentRole ? { "X-Agent-Role": options.agentRole } : {}), "Content-Length": Buffer.byteLength(body) },
      },
      (response) => {
        const chunks: Buffer[] = [];
        response.on("data", (chunk: Buffer) => chunks.push(chunk));
        response.on("end", () => resolve({ status: response.statusCode ?? 0, text: Buffer.concat(chunks).toString("utf8") }));
        response.on("error", reject);
      },
    );
    req.on("error", reject);
    req.end(body);
  });
  if (res.status < 200 || res.status >= 300) throw new Error(`MCP HTTP ${res.status} calling ${name}`);
  const json = JSON.parse(res.text) as { error?: { message?: string }; result?: { isError?: boolean; content?: Array<{ text?: string }> } };
  if (json.error) throw new Error(`MCP error calling ${name}: ${json.error.message ?? JSON.stringify(json.error)}`);
  if (json.result?.isError) throw new Error(`MCP tool ${name} failed: ${json.result.content?.[0]?.text}`);
  return json.result?.content?.[0]?.text ?? "";
}

/** Runs `fn` over `items` with at most `concurrency` in flight at once. */
async function runPooled<T>(items: T[], concurrency: number, fn: (item: T) => Promise<unknown>): Promise<void> {
  let cursor = 0;
  async function worker() {
    while (cursor < items.length) {
      const item = items[cursor++];
      await fn(item);
    }
  }
  await Promise.all(Array.from({ length: Math.min(concurrency, items.length) }, worker));
}

/** Id prefix for WID-080's synthetic render-budget elements — distinct from
 * every id the fixture builder (`scripts/e2e_fixture.py`) itself mints, so
 * cleanup can never collide with fixture content. */
export const PERF_SEED_PREFIX = "PERF-SEED";
const SEED_BATCH = 100;

/** Seeds `count` minimal `modules` elements (`PERF-SEED-0`..`PERF-SEED-<n-1>`)
 * directly through the fixture's own MCP server, so the tree/design-time
 * card can be measured at realistic scale. Concurrency-limited — the
 * fixture's storage backend is file-based and a fully unbounded fan-out
 * would just thrash it. `write_element` refuses a call without `intent`, so a
 * seed without it writes nothing and journals nothing (S67 waits on that
 * journal event to re-ask the Inbox feed, WID-048). Supply a parent to
 * exercise a wide lineage as well as a large tree.
 *
 * @implements WID-080
 * @implements WID-048
 */
export async function seedPerfElements(mcpPort: number, count: number, parent?: string): Promise<string[]> {
  const ids = Array.from({ length: count }, (_, i) => `${PERF_SEED_PREFIX}-${i}`);
  // One batch per chunk: a write with `parent` rewrites the parent's child list,
  // so 1 200 single writes grow quadratically (and concurrent ones close the
  // connection); `write_elements` takes the storage lock and refreshes the index once.
  for (let from = 0; from < ids.length; from += SEED_BATCH) {
    const text = await mcpCallTool(mcpPort, "write_elements", {
      elements: ids.slice(from, from + SEED_BATCH).map((id) => ({
        intent: "create",
        id,
        aspect: "modules",
        element_type: "module",
        title: `Perf seed ${id}`,
        derived_from: [],
        ...(parent ? { parent } : {}),
      })),
    });
    // A refused entry is reported in `results` without `isError`; a silent miss would shrink the seeded tree.
    if ((JSON.parse(text) as { status?: string }).status !== "ok") throw new Error(`seed batch at ${ids[from]} refused: ${text.slice(0, 500)}`);
  }
  return ids;
}

/** Deletes every element `seedPerfElements` created — always call from a
 * `finally`/`afterAll`, so a failed assertion never leaves the shared
 * fixture polluted for the specs that run after this one.
 *
 * @implements WID-080
 */
export async function deletePerfElements(mcpPort: number, ids: string[]): Promise<void> {
  await runPooled(ids, 16, (id) => mcpCallTool(mcpPort, "delete_element", { element_id: id, force: true }));
}

/** The element card scenarios' own elements: COM-1000 (the card the owner
 * reported), its parent MOD-003 and its source SRC-BUG-397. The fixture
 * builder mints none of them, so the specs seed and delete them themselves.
 *
 * @implements CON-094
 * @implements CON-095
 */
export const CARD_SEED_IDS = ["SRC-BUG-397", "MOD-003", "COM-1000"];

export async function seedElementCard(mcpPort: number): Promise<void> {
  // A refused write answers `status: error` without `isError`; a silent miss would leave an empty card.
  const write = async (args: Record<string, unknown>) => {
    const text = await mcpCallTool(mcpPort, "write_element", { intent: "create", ...args });
    if (/"status":\s*"error"/.test(text)) throw new Error(`seed ${String(args.id)} refused: ${text}`);
  };
  await write({ id: "SRC-BUG-397", aspect: "sources", element_type: "source", title: "VS Code migrates the MCP definition", derived_from: [] });
  await write({ id: "MOD-003", aspect: "modules", element_type: "module", title: "VS Code extension", derived_from: [] });
  await write({
    id: "COM-1000",
    aspect: "modules",
    element_type: "component",
    title: "Ensure .mcp.json defines specEditor",
    parent: "MOD-003",
    status: "reviewed",
    derived_from: ["SRC-BUG-397"],
    content: "The extension calls `ensure_mcp_json` on activation.\n\n- keeps other keys\n- never writes .vscode/mcp.json",
    attributes: { interface: "ensure_mcp_json()" },
  });
}

export async function deleteElementCard(mcpPort: number): Promise<void> {
  for (const id of [...CARD_SEED_IDS].reverse()) await mcpCallTool(mcpPort, "delete_element", { element_id: id, force: true });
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

export interface SeedFlowBudget {
  stage: string;
  time_in_stage_s: number;
  budget_s?: number | null;
  overrun_s?: number;
  is_over_budget?: boolean;
}

/** One `delivery_board` row of the seeded Delivery fixture. */
export interface SeedBoardRow {
  element: string;
  source: string | null;
  plan: string | null;
  where_now: { state: string; [k: string]: unknown };
  last_plan_event: string | null;
  next_step: string | null;
  question_id: string | null;
  title?: string | null;
  flow_budget?: SeedFlowBudget | null;
}

const seedRow = (row: Partial<SeedBoardRow> & Pick<SeedBoardRow, "element">): SeedBoardRow => ({
  source: null,
  plan: null,
  where_now: { state: "running" },
  last_plan_event: "task/started",
  next_step: "deploy",
  question_id: null,
  ...row,
});

/** Lanes of the seeded Delivery board: a source in Analysis, an element derived
 * from it in Coding and Testing, a question in Owner, a step in DevOps and a
 * breakpoint in Manager. Every element exists in the fixture project; the plan
 * ids are the board's own labels. */
export const SEED_BOARD_LANES: Array<{ lane: string; rows: SeedBoardRow[] }> = [
  { lane: "analysis", rows: [seedRow({ element: "SRC-BUG-1", source: "SRC-BUG-1", next_step: "finish_task" })] },
  { lane: "manager", rows: [seedRow({ element: "SRC-BP-1", source: "SRC-BP-1", where_now: { state: "waiting" } })] },
  {
    lane: "coding",
    rows: [seedRow({ element: "MOD-1", source: "SRC-BUG-1", plan: "PLAN-MOD-1", where_now: { state: "running", task_id: "PLAN-MOD-1::code:MOD-1" } })],
  },
  { lane: "testing", rows: [seedRow({ element: "IMP-1", source: "SRC-BUG-1", plan: "PLAN-MOD-1" })] },
  { lane: "devops", rows: [seedRow({ element: "STP-3", plan: "PLAN-STP-3", where_now: { state: "deploy", deploy_state: "waiting" } })] },
  {
    lane: "owner",
    rows: [seedRow({ element: "SCN-1", where_now: { state: "question", question_id: "Q-1" }, question_id: "Q-1" })],
  },
];

/** Elements whose `delivery_board` call is narrowed to a subtree. */
const SEED_SUBTREES: Record<string, string[]> = { "SCN-1": ["SCN-1", "STP-3"] };

/**
 * Answers `delivery_board` (and the breakpoint lifecycle read of the seeded
 * breakpoint row) from `SEED_BOARD_LANES`, so a Delivery spec owns its fixture
 * rows and needs no element or source in flight on the stand. The reply honours
 * `element_id` (the subtree in `SEED_SUBTREES`) and echoes the asked `window`;
 * `windowRows` adds rows for a window key, like an element with an older plan event;
 * `titles` gives seeded rows their element title (CON-088), by element id.
 */
export async function seedDeliveryBoard(
  page: Page,
  opts: {
    windowRows?: Record<string, SeedBoardRow[]>;
    calls?: Array<{ window: string; element_id?: string }>;
    titles?: Record<string, string>;
    flowBudgets?: Record<string, SeedFlowBudget>;
  } = {},
): Promise<void> {
  await page.route("**/mcp", async (route) => {
    const body = JSON.parse(route.request().postData() ?? "{}") as {
      id?: unknown;
      params?: { name?: string; arguments?: { window?: string; element_id?: string } };
    };
    const name = body.params?.name;
    let answer: unknown;
    if (name === "breakpoint_get") answer = { lifecycle_state: "active" };
    else if (name === "delivery_board") {
      const { window = "24h", element_id } = body.params?.arguments ?? {};
      opts.calls?.push({ window, ...(element_id ? { element_id } : {}) });
      const keep = element_id ? new Set(SEED_SUBTREES[element_id] ?? [element_id]) : null;
      const extra = opts.windowRows?.[window] ?? [];
      const lanes = SEED_BOARD_LANES.map(({ lane, rows }) => {
        const all = [...rows, ...(lane === "coding" ? extra : [])]
          .filter((r) => !keep || keep.has(r.element))
          .map((r) => ({
            ...r,
            ...(opts.titles?.[r.element] ? { title: opts.titles[r.element] } : {}),
            ...(opts.flowBudgets?.[r.element] ? { flow_budget: opts.flowBudgets[r.element] } : {}),
          }));
        return { lane, count: all.length, rows: all };
      });
      answer = { available: true, window, lanes };
    }
    if (!answer) return route.continue();
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify(answer) }] } }),
    });
  });
}

/** Opens the actions menu (the ⋮ of the footer) of a Delivery card. */
export async function openCardMenu(card: import("@playwright/test").Locator): Promise<void> {
  await card.locator("details.card-menu > summary").click();
}
