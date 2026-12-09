import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, PERF_SEED_PREFIX, readPorts } from "./helpers.js";

type CardPerformanceWindow = Window & { __viewCardPerformance: { firstRenderMs: number | null } };

test.use({ perfElements: 1200 });

/**
 * The stand is ready once its MCP server listens, but the server's start-up
 * warm-up (COM-1043: journal fold, projections, then the first atlas snapshot,
 * COM-1522) still runs in a background thread. On HOST-sn1 the snapshot of
 * the 1 200-element model took ~1.3 s and overlapped the page load: every
 * call of the first render answered 3-5x slower, `load_card` with ~575 ms of
 * server time and no connection wait. The measurement starts after the last
 * warm-up phase is journalled (COM-981), so start-up is not part of it.
 *
 * @implements WID-080
 */
async function waitForServerWarmup(mcpPort: number, projectDir: string): Promise<void> {
  await expect.poll(async () => {
    const { events } = JSON.parse(await mcpCallTool(mcpPort, "journal_query", {
      project_path: projectDir,
      kinds: ["server/starting", "server/warmup_crashed"],
      order: "asc",
      fields: "full",
    })) as { events: Array<{ kind: string; payload?: { phase?: string } }> };
    return events.some((e) => e.kind === "server/warmup_crashed" || e.payload?.phase === "snapshot");
  }, { message: "MCP server start-up warm-up finished (snapshot phase journalled)", timeout: 60_000, intervals: [100] }).toBe(true);
}

/**
 * S26 — first render of the tree and the design-time card must not exceed
 * 1.5 s once the project holds 1 200 elements (WID-080's budget, on top of
 * REQ-063's screenshot acceptance). Its own worker stand starts with 1 200
 * persisted synthetic children of the selected card, opens the design/text
 * view by page address,
 * and measures from navigation start to both the tree and the card body
 * showing loaded content. The worker fixture is isolated from other specs;
 * setup and cleanup never become part of the browser render measurement.
 *
 * @implements WID-080
 * @implements COM-515
 * @implements REQ-154 -- `perfElements` is a worker option: Playwright accepts
 * its `test.use` only at the top level of the file (SRC-BUG-996, E8).
 */

test.describe("S26 element view render budget", () => {
  test.setTimeout(5 * 60 * 1000);

  test("tree + design-time card render within 1.5s at 1200 elements @view-card", async ({ page }, testInfo) => {
    const ports = readPorts();
    const seededIds = Array.from({ length: 1200 }, (_, i) => `${PERF_SEED_PREFIX}-${i}`);
    const tools: string[] = [];
    page.on("request", (request) => {
      if (request.method() !== "POST" || !new URL(request.url()).pathname.endsWith("/mcp")) return;
      const body = request.postDataJSON();
      if (body?.method === "tools/call") tools.push(body.params.name);
    });
    await page.addInitScript(({ port, childCount }) => {
      (window as Window & { __SPEC_EDITOR_MCP_PORT__: number }).__SPEC_EDITOR_MCP_PORT__ = port;
      const timing = { firstRenderMs: null as number | null };
      (window as CardPerformanceWindow).__viewCardPerformance = timing;
      let painting = false;
      const rendered = () => {
        const card = document.querySelector('[data-view-card-id][data-element-id="MOD-1"][data-view-card-state="ready"]');
        const tree = document.querySelector(".element-item");
        return !!card?.getClientRects().length && !!tree?.getClientRects().length &&
          document.querySelectorAll('[data-testid="lineage-children"] [data-testid="lineage-row"]').length === childCount;
      };
      const observer = new MutationObserver(() => {
        if (painting || !rendered()) return;
        painting = true;
        // Two animation frames include a paint of the loaded DOM. Measure
        // from navigation inside the browser, independent of test polling.
        requestAnimationFrame(() => requestAnimationFrame(() => {
          if (!rendered()) { painting = false; return; }
          timing.firstRenderMs = performance.now();
          observer.disconnect();
        }));
      });
      observer.observe(document, { childList: true, subtree: true, attributes: true });
    }, { port: ports.mcpPort, childCount: seededIds.length });
    await waitForServerWarmup(ports.mcpPort, ports.projectDir);
    const qs = new URLSearchParams({ element: "MOD-1", time: "design", media: "text", window: "24h" });
    // Measure the aggregate used by this first render. A second call after
    // rendering would only prove the budget of an already-warmed source.
    const aggregateResponse = page.waitForResponse((response) => {
      const request = response.request();
      if (request.method() !== "POST" || !new URL(request.url()).pathname.endsWith("/mcp")) return false;
      const body = request.postDataJSON();
      return body?.method === "tools/call" && body.params.name === "load_card" && body.params.arguments.element_id === "MOD-1";
    });

    await page.goto(`${ports.baseUrl}?${qs.toString()}`, { waitUntil: "load" });
    const response = await aggregateResponse;
    expect(await response.finished()).toBeNull();
    const payload = await response.json();
    expect(payload.result.isError).not.toBe(true);
    const card = JSON.parse(payload.result.content[0].text);
    const timing = response.request().timing();
    const loadCardMs = timing.responseEnd;
    // Server time vs connection wait, so a miss names its cause (SRC-BUG-1568).
    const loadCardSplit = `server ${Math.round(timing.responseStart - timing.requestStart)} ms after ${Math.round(timing.requestStart)} ms wait`;
    expect(card.available).toBe(true);
    expect(card.title).toBeTruthy();
    await Promise.all([
      expect(page.locator('[data-testid="element-design-text"] [data-testid="design-header-title"]').first()).toHaveText(card.title, { timeout: 15_000 }),
      expect(page.getByTestId("design-text").getByTestId("design-section-skeleton")).toHaveCount(0),
      page.locator(".element-item").first().waitFor({ state: "visible", timeout: 15_000 }),
      expect(page.getByTestId("lineage-children").getByTestId("lineage-row")).toHaveCount(1200),
    ]);
    await page.waitForFunction(() => (window as CardPerformanceWindow).__viewCardPerformance.firstRenderMs !== null);
    const elapsedMs = await page.evaluate(() => (window as CardPerformanceWindow).__viewCardPerformance.firstRenderMs!);

    expect(tools.filter((tool) => tool === "list_all_elements"), "one shared tree and lineage batch for all 1200 children").toHaveLength(1);
    expect(tools.filter((tool) => tool === "load_card"), "only the selected card loads an aggregate").toHaveLength(1);
    expect(tools.filter((tool) => tool === "element_view"), "no view requests per lineage child").toHaveLength(0);
    testInfo.annotations.push({ type: "load_card_ms", description: String(loadCardMs) });
    await testInfo.attach("view-card-timings", {
      body: JSON.stringify({ elements: seededIds.length, lineageChildren: card.children.length, elapsedMs, loadCardMs }),
      contentType: "application/json",
    });
    expect(loadCardMs, "completed first load_card call at 1200 elements (REQ-048)").toBeGreaterThanOrEqual(0);
    expect(loadCardMs, `first load_card call at 1200 elements (REQ-048): ${loadCardSplit}`).toBeLessThanOrEqual(200);
    expect(elapsedMs, "first render of the tree and the design-time card").toBeLessThanOrEqual(1500);
    const screenshot = testInfo.outputPath("view-card-1200.png");
    await page.locator('[data-view-card-id]').first().screenshot({ path: screenshot });
    await testInfo.attach("view-card-1200", { path: screenshot, contentType: "image/png" });

    expect(card.children).toEqual(expect.arrayContaining(seededIds));
    expect(seededIds.every((id) => card.titles[id] === `Perf seed ${id}`)).toBe(true);
  });
});
