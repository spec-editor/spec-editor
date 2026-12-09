import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl } from "./helpers.js";

/** @implements REQ-392 @implements REQ-435 — measure complete MCP answers, including their JSON-RPC envelopes. */
function measureLoad(page: Page) {
  const calls: Array<{ name: string; args: Record<string, unknown> }> = [];
  const answers: Array<{ name: string; bytes: number }> = [];
  const pending: Promise<void>[] = [];
  const errors: string[] = [];
  let lastActivity = Date.now();
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (request) => {
    if (request.method() !== "POST" || !new URL(request.url()).pathname.endsWith("/mcp")) return;
    lastActivity = Date.now();
    const body = request.postDataJSON();
    if (body.method === "tools/call") calls.push({ name: body.params.name, args: body.params.arguments ?? {} });
  });
  page.on("response", (response) => {
    const request = response.request();
    if (request.method() !== "POST" || !new URL(request.url()).pathname.endsWith("/mcp")) return;
    pending.push((async () => {
      const body = await response.body();
      const rpc = request.postDataJSON();
      answers.push({ name: rpc.params?.name ?? rpc.method, bytes: body.byteLength });
      lastActivity = Date.now();
    })().catch((error) => { errors.push(String(error)); }));
  });
  return {
    calls, answers, errors,
    async settled() {
      await expect.poll(() => Date.now() - lastActivity).toBeGreaterThan(500);
      await Promise.all(pending);
    },
  };
}

const screens = [
  { time: "design", media: "text", elementId: "MOD-1", root: '[data-testid="element-design-text"]' },
  { time: "design", media: "image", view: "atlas", root: '[data-testid="canvas"]' },
  { time: "design", media: "dynamic", view: "interaction", root: '[data-testid="interaction-link-rule"]' },
  { time: "run", media: "text", elementId: "MOD-1", root: '[data-testid="element-runtime-text"]' },
  // Follows WID-098 / WID-088: Run × Image shows confirmations; the matrix lives in Design × Graph Traces.
  { time: "run", media: "image", view: "lifecycle", root: '[data-testid="view-run-image"]' },
  { time: "run", media: "dynamic", view: "run-events", root: '[data-testid="view-event-graph"]' },
  { time: "design", media: "dynamic", view: "timeline", root: '.agents-timeline-body' },
  { time: "design", media: "text", view: "report", root: '[data-testid="trace-report-row"]' },
  { time: "run", media: "image", view: "run-interaction", root: '[data-testid="interaction-link-rule"]' },
];

for (const screen of screens) {
  test(`${screen.time} × ${screen.media} ${screen.view ?? "element"} load stays under 2 MB @screen-payload-budget`, async ({ page }, testInfo) => {
    const load = measureLoad(page);
    await openElementViewByUrl(page, screen);
    await expect(page.locator(screen.root).first()).toBeVisible();
    await load.settled();
    expect(load.answers.length).toBeGreaterThan(0);
    expect(load.answers.reduce((sum, answer) => sum + answer.bytes, 0)).toBeLessThan(2_000_000);
    const fullLists = load.calls.filter((call) => call.name === "list_all_elements" && call.args.fields !== "tree");
    expect(fullLists.length, "the full element list is shared with the tree").toBeLessThanOrEqual(1);
    if (fullLists.length) {
      expect(load.calls.filter((call) => call.name === "list_all_elements" && call.args.fields === "tree")).toHaveLength(0);
    }
    for (const tool of ["journal_query", "query_runtime"]) {
      expect(load.calls.filter((call) => call.name === tool).length, `${tool} paging is bounded`).toBeLessThanOrEqual(2);
    }
    expect(load.errors).toEqual([]);
    await testInfo.attach("load-payloads", { body: JSON.stringify(load.answers), contentType: "application/json" });
    await testInfo.attach("screen", { body: await page.screenshot(), contentType: "image/png" });
  });
}

test("limit 1 returns one journal, runtime and list record @screen-payload-budget", async ({ stand }) => {
  for (const name of ["journal_query", "query_runtime", "list_all_elements"]) {
    const answer = JSON.parse(await mcpCallTool(stand.mcpPort, name, { limit: 1 }));
    expect(answer.error).toBeUndefined();
    expect(answer.events ?? answer.elements, name).toHaveLength(1);
  }
});

async function answer(route: Route, payload: unknown) {
  await route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({ jsonrpc: "2.0", id: route.request().postDataJSON().id,
      result: { content: [{ type: "text", text: JSON.stringify(payload) }] } }),
  });
}

for (const truncated of [false, true]) {
  test(`journal paging stops at ${truncated ? "the needed page count" : "the last page"} @screen-payload-budget`, async ({ page }) => {
    const calls: Record<string, unknown>[] = [];
    await page.route("**/mcp", async (route) => {
      const body = route.request().postDataJSON();
      if (body.params?.name !== "journal_query") return route.continue();
      calls.push(body.params.arguments);
      // Follows WID-138 and REQ-392: the timeline reads the window's pages until one reaches the
      // window end. The first page lies inside the window; later pages are at the load time,
      // so an endless journal needs exactly two pages.
      const ts = new Date(Date.now() - (calls.length === 1 ? 60_000 : 0)).toISOString();
      await answer(route, { events: [{ seq: calls.length, ts, kind: "task/claimed", elements: ["MOD-1"], payload: {} }], truncated });
    });
    await openElementViewByUrl(page, { time: "design", media: "dynamic", view: "timeline" });
    await expect(page.locator(".agents-timeline-body")).toBeVisible();
    await page.waitForTimeout(600);
    expect(calls).toHaveLength(truncated ? 2 : 1);
    expect(calls[0]).toMatchObject({ limit: 200, fields: "summary" });
    if (truncated) expect(calls[1].min_seq).toBe(2);
  });

  test(`runtime paging stops at ${truncated ? "the needed page count" : "the last page"} @screen-payload-budget`, async ({ page }) => {
    const calls: Record<string, unknown>[] = [];
    await page.route("**/mcp", async (route) => {
      const body = route.request().postDataJSON();
      if (body.params?.name !== "query_runtime") return route.continue();
      calls.push(body.params.arguments);
      await answer(route, { events: [], next_cursor: truncated ? 100 - calls.length : null });
    });
    await openElementViewByUrl(page, { time: "run", media: "image", view: "run-interaction" });
    await expect(page.getByTestId("interaction-link-rule")).toBeVisible();
    await page.waitForTimeout(600);
    expect(calls).toHaveLength(truncated ? 2 : 1);
    expect(calls[0].limit).toBe(200);
    if (truncated) expect(calls[1].cursor).toBe(99);
  });
}

test("matrix attributes belong to its shown page @screen-payload-budget", async ({ page }) => {
  const elements = Array.from({ length: 121 }, (_, index) => ({
    id: `REQ-${index}`, title: `Requirement ${index}`, element_type: "requirement", aspect: "requirements",
    status: "draft", parent: null, children: [], relationships: {},
  }));
  const requested: string[][] = [];
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    if (body.params?.name === "list_all_elements") return answer(route, { elements, total: elements.length });
    if (body.params?.name === "element_attributes") {
      const ids: string[] = body.params.arguments.element_ids;
      requested.push(ids);
      return answer(route, { attributes: Object.fromEntries(ids.map((id) => [id, { acceptance: [] }])) });
    }
    return route.continue();
  });
  // Follows WID-088: exercise the matrix on its current Design × Graph Traces address.
  await openElementViewByUrl(page, { time: "design", media: "image", view: "trace" });
  await expect(page.getByTestId("coverage-matrix-row")).toHaveCount(60);
  await expect.poll(() => requested.length).toBe(1);
  expect(requested[0].sort()).toEqual(elements.slice(0, 60).map((element) => element.id).sort());
  await page.getByTestId("coverage-matrix-paging").getByRole("button", { name: "Next" }).click();
  await expect.poll(() => requested.length).toBe(2);
  expect(requested[1].sort()).toEqual(elements.slice(60, 120).map((element) => element.id).sort());
});

test("tree paging accepts null on the last page @screen-payload-budget", async ({ page }) => {
  const offsets: number[] = [];
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    if (body.params?.name !== "list_all_elements") return route.continue();
    const offset = body.params.arguments.offset ?? 0;
    offsets.push(offset);
    await answer(route, {
      elements: [{ id: offset ? "MOD-1" : "REQ-1", title: "Tree row", aspect: "requirements", element_type: "requirement", status: "draft" }],
      total: 2, next_offset: offset ? null : 1,
    });
  });
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "run", media: "text", viewTestId: "element-runtime-text" });
  await expect(page.locator(".element-item").first()).toBeVisible();
  expect(offsets).toEqual([0, 1]);
});
