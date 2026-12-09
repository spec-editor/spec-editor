import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * Run × text log: the logging switch of the selected node and the empty window.
 * The MCP calls the log makes (query_runtime, get_trace, set_trace) are served
 * from a small in-memory node so the origin of the level and the events that a
 * newly enabled level produces are deterministic.
 */

// The fixture's module: the OSS fixture has no WID-* element, and an unknown id shows the card error instead of the log.
const NODE = "MOD-1";

interface Node {
  level: string;
  origin: string;
  events: Array<{ seq: number; ts: string; level: string; element_id: string; operation: string; message: string }>;
  setTraceArgs: Array<Record<string, unknown>>;
}

async function mockNode(page: Page, node: Node): Promise<void> {
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON?.() as
      | { id?: number; params?: { name?: string; arguments?: Record<string, unknown> } }
      | undefined;
    const name = body?.params?.name;
    let payload: unknown;
    if (name === "query_runtime") {
      payload = { events: node.events, next_cursor: null };
    } else if (name === "get_trace") {
      payload = { level: node.level, origin: node.origin };
    } else if (name === "set_trace") {
      const args = body?.params?.arguments ?? {};
      node.setTraceArgs.push(args);
      node.level = String(args.level);
      node.origin = "own";
      if (node.level === "debug") {
        node.events = [
          { seq: 1, ts: "2026-10-06T10:00:00Z", level: "debug", element_id: NODE, operation: "probe", message: "debug event" },
        ];
      }
      payload = { ok: true };
    } else {
      await route.fallback();
      return;
    }
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body?.id ?? 1,
        result: { content: [{ type: "text", text: JSON.stringify(payload) }] },
      }),
    });
  });
}

async function openRunTextLog(page: Page, elementId?: string): Promise<void> {
  await openElementViewByUrl(page, { elementId, time: "run", media: "text", viewTestId: "run-text-log" });
  await expect(page.getByTestId("run-text-log")).toHaveAttribute("data-spec-id", "WID-101");
}

/** @implements WID-101 */
test("Run × Text opens the whole-system event log @run-text-log-view", async ({ page }) => {
  const node: Node = { level: "info", origin: "own", events: [], setTraceArgs: [] };
  await mockNode(page, node);
  await openRunTextLog(page);
  await expect(page.getByTestId("run-text-log-filter-level")).toBeVisible();
  // CON-048: the logging switch belongs to a selected node; the whole system has none.
  await expect(page.getByTestId("run-text-log-level")).toHaveCount(0);
  await expect(page.locator('[data-spec-id="CON-049"]')).toContainText(/no events in the window/i);
});

for (const elementId of [NODE, undefined]) {
  /** @implements REQ-402 */
  test(`Log shows only formatted event times ${elementId ? "with an element selected" : "without a selection"} @log-no-raw-timestamps`, async ({ page }, testInfo) => {
    const errors: string[] = [];
    page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
    page.on("pageerror", (error) => errors.push(error.message));
    const node: Node = {
      level: "info", origin: "own", setTraceArgs: [],
      events: [0, 1, 2].map((i) => ({
        seq: i + 1, ts: `2026-10-06T10:00:0${i}Z`, level: "info", element_id: NODE,
        operation: "probe", message: i < 2 ? "repeated event" : "last event",
      })),
    };
    await mockNode(page, node);
    await page.route("**/mcp", async (route) => {
      const body = route.request().postDataJSON();
      if (body?.params?.name !== "load_card" || body.params.arguments?.time !== "run-time") return route.fallback();
      const payload = {
        available: true, event_count: node.events.length, kind_counts: { operation: node.events.length },
        last_events: node.events.map((event) => ({ seq: event.seq, ts: event.ts, kind: "operation" })),
      };
      await route.fulfill({ json: { jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify(payload) }] } } });
    });
    await openRunTextLog(page, elementId);
    if (elementId) {
      // A graph-bin link supplies an ISO `at` time; it must only filter the log.
      const address = new URL(page.url());
      address.searchParams.set("at", "2026-10-06T10:00:00Z");
      await page.goto(address.toString());
      await expect(page.getByTestId("runtime-event-count")).toHaveText("3");
    }
    const view = page.getByTestId(elementId ? "element-runtime-text" : "run-text-log");
    const lines = page.getByTestId("run-text-log-line");
    await expect(lines).toHaveCount(2);
    for (const time of await lines.locator('[data-field="time"]').allTextContents()) {
      expect(time).toMatch(/^\d{2}:\d{2}:\d{2}$/);
    }
    await page.getByTestId("run-text-log-count").click();
    await expect(page.getByTestId("run-text-log-times")).toHaveText(/^\d{2}:\d{2}:\d{2} \d{2}:\d{2}:\d{2}$/);
    await expect(view).not.toContainText(/\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}/);
    await expect(view.getByTestId("runtime-last-events")).toHaveCount(0);
    await testInfo.attach("log-no-raw-timestamps", { body: await page.screenshot(), contentType: "image/png" });
    expect(errors, "Log renders without console errors").toEqual([]);
  });
}

for (const summaryState of ["pending", "failed", "unavailable"] as const) {
  /** @implements WID-101 */
  test(`element log stays visible when its summary is ${summaryState} @run-text-log-view`, async ({ page }) => {
    const node: Node = { level: "info", origin: "own", events: [], setTraceArgs: [] };
    await mockNode(page, node);
    const pendingSummaries: Route[] = [];
    let summaryRequested = false;
    await page.route("**/mcp", async route => {
      const body = route.request().postDataJSON();
      if (body?.params?.name !== "load_card" || body.params.arguments?.element_id !== NODE || body.params.arguments?.time !== "run-time") {
        await route.fallback();
        return;
      }
      summaryRequested = true;
      if (summaryState === "pending") {
        pendingSummaries.push(route);
        return;
      }
      const payload = summaryState === "failed"
        ? { error: "Summary unavailable" }
        : { available: false, reason: "No runtime summary" };
      await route.fulfill({ json: { jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify(payload) }] } } });
    });
    try {
      await openRunTextLog(page, NODE);
      await expect.poll(() => summaryRequested).toBe(true);
      const summary = page.getByTestId("element-runtime-text").locator('[data-view-card-id="WID-080"]');
      if (summaryState === "failed") await expect(summary).toContainText("Summary unavailable");
      if (summaryState === "unavailable") await expect(summary).toContainText("No runtime summary");
      if (summaryState === "pending") await expect(summary).toContainText("did not respond within");
      await expect(page.getByTestId("run-text-log-level")).toBeVisible();
      await page.getByTestId("run-text-log-level").selectOption("debug");
      await expect(page.getByTestId("run-text-log-line")).toContainText("debug event");
    } finally {
      for (const route of pendingSummaries) await route.abort();
    }
  });
}

/**
 * @implements WID-101
 * @implements CON-048
 */
test("switching the node to debug makes debug events appear @run-text-log-level", async ({ page }) => {
  const node: Node = { level: "info", origin: "inherited from SCR-006", events: [], setTraceArgs: [] };
  await mockNode(page, node);
  await openRunTextLog(page, NODE);
  const log = page.locator('[data-spec-id="WID-101"]');
  const effective = log.locator('[data-testid="run-text-log-effective"]');
  await expect(effective).toContainText("info");
  await expect(effective).toContainText("inherited");
  await expect(effective).toContainText("SCR-006");
  await expect(log.locator('[data-testid="run-text-log-line"]')).toHaveCount(0);

  await log.locator('[data-testid="run-text-log-level"]').selectOption("debug");

  await expect(effective).toContainText("debug");
  await expect(effective).toContainText("own");
  await expect(effective).not.toContainText("inherited");
  await expect(effective).not.toContainText("SCR-006");
  const debugLine = log.locator('[data-testid="run-text-log-line"]').first();
  await expect(debugLine).toContainText("debug event");
  await expect(debugLine.locator('[data-field="level"]')).toContainText("debug");
  expect(node.setTraceArgs).toHaveLength(1);
  expect(node.setTraceArgs[0]).toMatchObject({ level: "debug" });
  expect(node.setTraceArgs[0].ttl).toBeGreaterThan(0);
});

/**
 * @implements WID-101
 */
test("log view: newest line at the bottom, five fields, live event, older on scroll-up @run-text-log-view", async ({ page }) => {
  const mk = (seq: number) => ({
    seq,
    ts: `2026-10-06T10:00:${String(seq % 60).padStart(2, "0")}Z`,
    level: "info",
    element_id: NODE,
    operation: `op${seq}`,
    message: `message ${seq}`,
  });
  const newest = Array.from({ length: 60 }, (_, i) => mk(101 + i));
  const older = Array.from({ length: 5 }, (_, i) => mk(96 + i));
  let live = false;
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON?.() as
      | { id?: number; params?: { name?: string; arguments?: Record<string, unknown> } }
      | undefined;
    const name = body?.params?.name;
    let payload: unknown;
    if (name === "query_runtime") {
      payload = body?.params?.arguments?.cursor
        ? { events: older, next_cursor: null }
        : { events: live ? [...newest, mk(161)] : newest, next_cursor: 100 };
    } else if (name === "get_trace") {
      payload = { level: "info", origin: "own" };
    } else {
      await route.fallback();
      return;
    }
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body?.id ?? 1,
        result: { content: [{ type: "text", text: JSON.stringify(payload) }] },
      }),
    });
  });
  await openRunTextLog(page, NODE);
  const lines = page.locator('[data-testid="run-text-log-line"]');
  await expect(lines).toHaveCount(60);
  await expect(lines.last()).toContainText("op160");
  for (const f of ["time", "level", "element", "event", "message"]) {
    await expect(lines.last().locator(`[data-field="${f}"]`)).not.toBeEmpty();
  }

  live = true;
  await expect(lines).toHaveCount(61, { timeout: 10_000 });
  await expect(lines.last()).toContainText("op161");

  await page.locator('[data-testid="run-text-log-lines"]').evaluate((el) => {
    el.scrollTop = 0;
    el.dispatchEvent(new Event("scroll"));
  });
  await expect(lines).toHaveCount(66);
  await expect(lines.first()).toContainText("op96");
});

/**
 * Fixture events over two days: pill count and jump-to-bottom, a date header per
 * day, HH:MM:SS time cells, and the reference screenshot.
 * @implements WID-101
 */
test("log view: pill, jump to bottom, date header per day, HH:MM:SS cells @run-text-log-pill", async ({ page }) => {
  const mk = (seq: number, day: string) => ({
    seq,
    ts: `${day}T12:00:${String(seq % 60).padStart(2, "0")}Z`,
    level: "info",
    element_id: NODE,
    operation: `op${seq}`,
    message: `message ${seq}`,
  });
  const dayOf = (seq: number) => (seq < 130 ? "2026-10-05" : "2026-10-06");
  const newest = Array.from({ length: 60 }, (_, i) => mk(101 + i, dayOf(101 + i)));
  const older = Array.from({ length: 5 }, (_, i) => mk(96 + i, "2026-10-05"));
  let extra = 0;
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON?.() as
      | { id?: number; params?: { name?: string; arguments?: Record<string, unknown> } }
      | undefined;
    const name = body?.params?.name;
    let payload: unknown;
    if (name === "query_runtime") {
      const added = Array.from({ length: extra }, (_, i) => mk(161 + i, "2026-10-06"));
      payload = body?.params?.arguments?.cursor
        ? { events: older, next_cursor: null }
        : { events: [...newest, ...added], next_cursor: 100 };
    } else if (name === "get_trace") {
      payload = { level: "info", origin: "own" };
    } else {
      await route.fallback();
      return;
    }
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body?.id ?? 1,
        result: { content: [{ type: "text", text: JSON.stringify(payload) }] },
      }),
    });
  });
  await openRunTextLog(page, NODE);
  const lines = page.locator('[data-testid="run-text-log-line"]');
  const box = page.locator('[data-testid="run-text-log-lines"]');
  const pill = page.locator('[data-testid="run-text-log-pill"]');
  await expect(lines).toHaveCount(60);
  await expect(lines.last()).toContainText("op160");
  await expect(page.locator('[data-testid="run-text-log-date"]')).toHaveCount(2);
  for (const t of await lines.locator('[data-field="time"]').allTextContents()) {
    expect(t).toMatch(/^\d{2}:\d{2}:\d{2}$/);
  }
  await expect(page.locator('[data-spec-id="WID-101"]')).toHaveScreenshot("run-text-log.png", {
    maxDiffPixelRatio: 0.05,
  });

  // Scroll up (not to the top, so no older page loads): auto-scroll stops, new events raise the pill.
  await box.evaluate((el) => {
    el.scrollTop = el.scrollHeight / 2;
    el.dispatchEvent(new Event("scroll"));
  });
  extra = 2;
  await expect(lines).toHaveCount(62, { timeout: 10_000 });
  await expect(pill).toHaveText("2 new events");

  await pill.click();
  await expect(pill).toHaveCount(0);
  await expect(lines.last()).toContainText("op162");
  expect(await box.evaluate((el) => el.scrollHeight - el.scrollTop - el.clientHeight)).toBeLessThan(8);

  // Auto-scroll is on again: the next event follows without a pill.
  extra = 3;
  await expect(lines).toHaveCount(63, { timeout: 10_000 });
  await expect(lines.last()).toContainText("op163");
  await expect(pill).toHaveCount(0);
});

/**
 * @implements WID-101
 * @implements CON-049
 */
test("empty window says so and shows the effective level @run-text-log-empty", async ({ page }) => {
  const node: Node = { level: "warn", origin: "own", events: [], setTraceArgs: [] };
  await mockNode(page, node);
  await openRunTextLog(page, NODE);
  const empty = page.locator('[data-spec-id="CON-049"]');
  await expect(empty).toContainText(/no events in the window/i);
  await expect(empty).toContainText("warn");
});

/**
 * @implements WID-101
 * @implements CON-057
 */
test("filters are sent with every query_runtime call @run-text-log-filters", async ({ page }) => {
  const queries: Array<Record<string, unknown>> = [];
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON?.() as
      | { id?: number; params?: { name?: string; arguments?: Record<string, unknown> } }
      | undefined;
    const name = body?.params?.name;
    let payload: unknown;
    if (name === "query_runtime") {
      const args = body?.params?.arguments ?? {};
      queries.push(args);
      const all = [
        { seq: 1, ts: "2026-10-06T10:00:00Z", level: "error", element_id: NODE, operation: "a", message: "one", signature: "sig-a" },
        { seq: 2, ts: "2026-10-06T10:00:01Z", level: "error", element_id: NODE, operation: "b", message: "two", signature: "sig-b" },
      ];
      payload = { events: all.filter((e) => !args.signature || e.signature === args.signature), next_cursor: null };
    } else if (name === "get_trace") {
      payload = { level: "info", origin: "own" };
    } else {
      await route.fallback();
      return;
    }
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body?.id ?? 1,
        result: { content: [{ type: "text", text: JSON.stringify(payload) }] },
      }),
    });
  });
  await openRunTextLog(page, NODE);
  const lines = page.locator('[data-testid="run-text-log-line"]');
  await expect(lines).toHaveCount(2);

  await page.locator('[data-testid="run-text-log-filter-level"]').selectOption("error");
  await page.locator('[data-testid="run-text-log-filter-event"]').fill("a");
  await page.locator('[data-testid="run-text-log-filter-element"]').fill(NODE);
  await page.locator('[data-testid="run-text-log-filter-signature"]').fill("sig-a");
  await expect(lines).toHaveCount(1);
  const last = queries[queries.length - 1];
  expect(last).toMatchObject({ level: "error", event: "a", element: NODE, signature: "sig-a" });
});

/**
 * Stored events of several levels, kinds and elements; the mock applies the
 * filters the way query_runtime does, so the lines left are the matching ones.
 *
 * @implements WID-101
 * @implements CON-057
 */
test("level, kind and element filters narrow the log @run-text-log-filters", async ({ page }) => {
  const OTHER = "WID-999";
  const ev = (seq: number, level: string, element_id: string, operation: string) => ({
    seq, ts: `2026-10-06T10:00:0${seq}Z`, level, element_id, operation, message: `m${seq}`,
  });
  const all = [
    ev(1, "info", NODE, "alpha"),
    ev(2, "error", NODE, "alpha"),
    ev(3, "error", NODE, "beta"),
    ev(4, "error", OTHER, "beta"),
    ev(5, "warn", OTHER, "alpha"),
  ];
  const rank = ["error", "warn", "info", "debug", "trace"];
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON?.() as
      | { id?: number; params?: { name?: string; arguments?: Record<string, unknown> } }
      | undefined;
    const name = body?.params?.name;
    let payload: unknown;
    if (name === "query_runtime") {
      const a = body?.params?.arguments ?? {};
      const events = all.filter(
        (e) =>
          (!a.level || rank.indexOf(e.level) <= rank.indexOf(String(a.level))) &&
          (!a.event || e.operation === a.event) &&
          (!a.element || e.element_id === a.element),
      );
      payload = { events, next_cursor: null };
    } else if (name === "get_trace") {
      payload = { level: "info", origin: "own" };
    } else {
      await route.fallback();
      return;
    }
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body?.id ?? 1,
        result: { content: [{ type: "text", text: JSON.stringify(payload) }] },
      }),
    });
  });
  await openRunTextLog(page, NODE);
  const lines = page.locator('[data-testid="run-text-log-line"]');
  await expect(lines).toHaveCount(3);

  await page.locator('[data-testid="run-text-log-filter-level"]').selectOption("error");
  await expect(lines).toHaveCount(2);
  for (const t of await lines.allTextContents()) expect(t).not.toContain("m1");

  await page.locator('[data-testid="run-text-log-filter-event"]').fill("beta");
  await expect(lines).toHaveCount(1);
  expect(await lines.first().textContent()).toContain("beta");

  await page.locator('[data-testid="run-text-log-filter-element"]').fill(OTHER);
  await expect(lines).toHaveCount(1);
  expect(await lines.first().textContent()).toContain(OTHER);
  expect(await lines.first().textContent()).not.toContain(NODE);
});

/**
 * @implements WID-101
 * @implements CON-056
 */
test("heartbeats are hidden by default @run-text-log-heartbeats", async ({ page }) => {
  const queries: Array<Record<string, unknown>> = [];
  const hb = (seq: number, operation: string) => ({
    seq, ts: "2026-10-06T10:00:00Z", level: "info", element_id: NODE, operation, message: "alive",
  });
  const work = { seq: 1, ts: "2026-10-06T10:00:00Z", level: "info", element_id: NODE, operation: "agent/run", message: "work" };
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON?.() as
      | { id?: number; params?: { name?: string; arguments?: Record<string, unknown> } }
      | undefined;
    const name = body?.params?.name;
    let payload: unknown;
    if (name === "query_runtime") {
      const args = body?.params?.arguments ?? {};
      queries.push(args);
      const excluded = (args.exclude_events as string[] | undefined) ?? [];
      const all = [work, hb(2, "agent/heartbeat"), hb(3, "engine/heartbeat")];
      payload = { events: all.filter((e) => !excluded.includes(e.operation)), next_cursor: null };
    } else if (name === "get_trace") {
      payload = { level: "info", origin: "own" };
    } else {
      await route.fallback();
      return;
    }
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body?.id ?? 1,
        result: { content: [{ type: "text", text: JSON.stringify(payload) }] },
      }),
    });
  });
  await openRunTextLog(page, NODE);
  const lines = page.locator('[data-testid="run-text-log-line"]');
  await expect(lines).toHaveCount(1);
  expect(queries[0].limit).toBe(200);
  expect(queries[0].exclude_events).toEqual(expect.arrayContaining(["agent/heartbeat", "engine/heartbeat"]));

  await page.locator('[data-testid="run-text-log-heartbeats"]').check();
  await expect(lines).toHaveCount(3);
  expect(queries[queries.length - 1].exclude_events).toBeUndefined();
});

/**
 * @implements WID-101
 * @implements CON-049
 */
test("a failed read shows an error state, not the empty message @run-text-log-store-error", async ({ page }) => {
  let migrated = false;
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON?.() as { id?: number; params?: { name?: string } } | undefined;
    const name = body?.params?.name;
    let result: unknown;
    if (name === "query_runtime") {
      result = migrated
        ? { content: [{ type: "text", text: JSON.stringify({
            events: [{ seq: 1, ts: "2026-10-06T10:00:00Z", level: "info", element_id: NODE, operation: "probe", message: "after migration" }],
            next_cursor: null,
          }) }] }
        : { isError: true, content: [{ type: "text", text: "no such column: signature" }] };
    } else if (name === "get_trace") {
      result = { content: [{ type: "text", text: JSON.stringify({ level: "info", origin: "own" }) }] };
    } else {
      await route.fallback();
      return;
    }
    await route.fulfill({ contentType: "application/json", body: JSON.stringify({ jsonrpc: "2.0", id: body?.id ?? 1, result }) });
  });
  await openRunTextLog(page, NODE);
  const view = page.locator('[data-spec-id="WID-101"]');
  await expect(view).toContainText("The event store needs migration: no such column: signature");
  await expect(view).not.toContainText(/no events in the window/i);

  migrated = true; // the store migrated its own schema; the next poll succeeds
  await expect(page.getByTestId("run-text-log-line")).toHaveCount(1, { timeout: 10_000 });
  await expect(view).not.toContainText("needs migration");
});

/** @implements REQ-401 */
test("Log event code link points to production code, never a test file @log-code-link-production", async ({ page }, testInfo) => {
  const errors: string[] = [];
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
  page.on("pageerror", (error) => errors.push(error.message));
  const ids = ["MOD-1", "MOD-2", "MOD-3"];
  const node: Node = {
    level: "info",
    origin: "own",
    events: ids.map((id, i) => ({ seq: i + 1, ts: `2026-10-06T10:00:0${i}Z`, level: "info", element_id: id, operation: `probe${i}`, message: `event ${id}` })),
    setTraceArgs: [],
  };
  const bindings: Record<string, Array<{ path: string; line: number }>> = {
    "MOD-1": [{ path: "tests/test_probe.py", line: 3 }, { path: "src/probe/engine.py", line: 12 }],
    "MOD-2": [{ path: "tests/test_other.py", line: 5 }],
    "MOD-3": [],
  };
  await mockNode(page, node);
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON?.() as
      | { id?: number; params?: { name?: string; arguments?: Record<string, unknown> } }
      | undefined;
    if (body?.params?.name !== "code_bindings") return route.fallback();
    const asked = (body.params.arguments?.element_ids as string[] | undefined) ?? [];
    const payload = { by_element: Object.fromEntries(asked.map((id) => [id, { bindings: bindings[id] ?? [] }])) };
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id ?? 1, result: { content: [{ type: "text", text: JSON.stringify(payload) }] } }),
    });
  });
  await openRunTextLog(page);
  const lines = page.getByTestId("run-text-log-line");
  await expect(lines).toHaveCount(3);
  const links = page.getByTestId("run-text-log-site");
  await expect(links).toHaveCount(1);
  await expect(links.first()).toHaveText("src/probe/engine.py:12");
  await expect(links.first()).toHaveAttribute("href", /src\/probe\/engine\.py:12$/);
  for (const href of await links.evaluateAll((els) => els.map((el) => el.getAttribute("href") ?? ""))) {
    expect(href).not.toMatch(/(^|\/)(tests?|__tests__|e2e)\/|test_[^/]*\.py|\.(test|spec)\.[jt]sx?/);
  }
  // Events whose only binding is a test file, or that have none, show no link.
  await expect(lines.filter({ hasText: "event MOD-2" }).getByTestId("run-text-log-site")).toHaveCount(0);
  await expect(lines.filter({ hasText: "event MOD-3" }).getByTestId("run-text-log-site")).toHaveCount(0);
  await testInfo.attach("log-code-link-production", { body: await page.screenshot(), contentType: "image/png" });
  expect(errors, "Log renders without console errors").toEqual([]);
});

/** @implements REQ-394 */
test("Run × Text › Log reads code_bindings once per load @log-code-bindings-once", async ({ page }, testInfo) => {
  const ids = ["MOD-1", "MOD-2", "MOD-3"];
  const node: Node = {
    level: "info",
    origin: "own",
    events: ids.map((id, i) => ({ seq: i + 1, ts: `2026-10-06T10:00:0${i}Z`, level: "info", element_id: id, operation: "probe", message: `event ${id}` })),
    setTraceArgs: [],
  };
  const bindingCalls: Array<Record<string, unknown>> = [];
  await mockNode(page, node);
  // Registered after mockNode so it runs first; everything but code_bindings falls through to the node mock.
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON?.() as
      | { id?: number; params?: { name?: string; arguments?: Record<string, unknown> } }
      | undefined;
    if (body?.params?.name !== "code_bindings") return route.fallback();
    bindingCalls.push(body.params.arguments ?? {});
    const asked = (body.params.arguments?.element_ids as string[] | undefined) ?? [];
    const payload = { by_element: Object.fromEntries(asked.map((id) => [id, { bindings: [] }])) };
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id ?? 1, result: { content: [{ type: "text", text: JSON.stringify(payload) }] } }),
    });
  });
  await openRunTextLog(page);
  await expect(page.getByTestId("run-text-log")).toContainText("event MOD-3");
  await page.waitForTimeout(500);
  expect(bindingCalls).toHaveLength(1);
  expect([...(bindingCalls[0].element_ids as string[])].sort()).toEqual(ids);
  await testInfo.attach("run-text-log", { body: await page.screenshot(), contentType: "image/png" });
});
