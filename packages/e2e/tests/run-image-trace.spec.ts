import { expect, type Locator, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, readPorts, mcpCallTool } from "./helpers.js";

/**
 * Run × image, tab «Trace»: opens by default, lists the run-time confirmations
 * of the elements in scope (no design-time bars, no coverage table), the
 * observation window decides sign (a) «events in window», and the sign filter
 * keeps rows by sign. The operation log is stubbed at the `journal_query`
 * call, so the signs are deterministic: requirement A has only an old event
 * of its code running (sign a), requirement B a fresh passed live acceptance
 * (sign b) of run RUN-B, requirement C nothing.
 *
 * @implements SCR-009
 * @implements CON-039
 * @implements WID-098
 * @implements CON-040
 */
const HOUR = 3600e3;
const [A, B, C] = ["RT-REQ-00", "RT-REQ-01", "RT-REQ-02"];
const SEEDS = [A, B, C];

/** Answers `journal_query` from a fixed log, honouring `since_ts` like the real store. */
async function stubLog(page: Page): Promise<void> {
  const now = Date.now();
  const log = [
    { kind: "task/run", ts: now - 3 * HOUR, elements: [A], payload: {} },
    { kind: "gate/decision", ts: now - 0.1 * HOUR, env: "HOST-local", run_id: "RUN-B", elements: [B], payload: { verdict: "passed" } },
  ];
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON() as { id?: number; method?: string; params?: { name?: string; arguments?: { since_ts?: string } } };
    if (body?.method !== "tools/call" || body.params?.name !== "journal_query") return route.continue();
    const since = Date.parse(body.params?.arguments?.since_ts ?? "") || 0;
    const payload = { events: log.filter((e) => e.ts >= since).map((e, i) => ({ ...e, seq: i + 1, ts: new Date(e.ts).toISOString() })), truncated: false };
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify(payload) }] } }),
    });
  });
}

async function openTrace(page: Page, params: { elementId?: string; window?: string }): Promise<void> {
  await openElementViewByUrl(page, {
    elementId: params.elementId ?? "",
    time: "run",
    media: "image",
    window: params.window,
    viewTestId: "view-run-image",
  });
}

const row = (page: Page, id: string): Locator => page.locator(`[data-testid="run-confirmation-row"][data-element-id="${id}"]`);
const filter = (page: Page, sign: string): Locator => page.locator(`[data-testid="run-sign-${sign}"] input`);
const shownIds = (page: Page): Promise<string[]> =>
  page.locator('[data-testid="run-confirmation-row"]').evaluateAll((rows) => rows.map((r) => r.getAttribute("data-element-id") ?? ""));

test.beforeAll(async () => {
  const { mcpPort } = readPorts();
  for (const id of SEEDS) {
    await mcpCallTool(mcpPort, "delete_element", { element_id: id, force: true }).catch(() => {});
    const text = await mcpCallTool(mcpPort, "write_element", {
      intent: "create", id, aspect: "non_functional", element_type: "requirement",
      title: `Seed ${id}`, status: "confirmed", derived_from: [],
    });
    if (/"status":\s*"error"/.test(text)) throw new Error(`seed ${id} failed: ${text}`);
  }
});

test.afterAll(async () => {
  const { mcpPort } = readPorts();
  for (const id of SEEDS) await mcpCallTool(mcpPort, "delete_element", { element_id: id, force: true }).catch(() => {});
});


test("run image opens the Trace tab by default @run-image-trace-tab", async ({ page }) => {
  await openTrace(page, { elementId: "MOD-1" });
  expect(new URL(page.url()).searchParams.get("tab")).toBeNull();
  await expect(page.locator('[data-testid="run-image-tab-trace"]')).toHaveCount(0);
  await expect(page.locator('[data-testid="run-image-tab-interaction"]')).toHaveCount(0);
  await expect(page.getByTestId("view-run-image").locator(".react-flow")).toBeVisible();
});

test("run image Trace shows run-time confirmations, a working filter and no design-time bars @run-image-trace-confirmations", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
  page.on("pageerror", (e) => consoleErrors.push(e.message));
  await page.setViewportSize({ width: 1440, height: 900 });
  await stubLog(page);
  await openTrace(page, { window: "24h" });

  const view = page.getByTestId("view-run-image");
  await expect(view.locator('[data-spec-id="WID-098"]')).toBeVisible();
  // Confirmed or not, when, and the run link.
  await expect(row(page, A)).toHaveAttribute("data-confirmed", "true");
  await expect(row(page, A).getByTestId("run-confirmation-time").locator("time")).toHaveAttribute("datetime", /\d{4}-\d\d-\d\dT/);
  await expect(row(page, B)).toHaveAttribute("data-confirmed", "true");
  await expect(row(page, B).getByTestId("run-confirmation-run-link")).toHaveAttribute("href", /element=RUN-B/);
  await expect(row(page, C)).toHaveAttribute("data-confirmed", "false");
  await expect(row(page, C).getByTestId("run-confirmation-status")).toHaveText("not confirmed");

  // Every offered checkbox changes the rows shown.
  const signs = await page.locator('[data-testid^="run-sign-"]:not([data-testid="run-sign-filter"])').evaluateAll((ls) => ls.map((l) => l.getAttribute("data-testid")!.slice("run-sign-".length)));
  expect(signs.sort()).toEqual(["accepted", "events", "none"]);
  for (const sign of signs) {
    const before = await shownIds(page);
    await filter(page, sign).uncheck();
    await expect.poll(() => shownIds(page)).not.toEqual(before);
    await filter(page, sign).check();
    await expect.poll(() => shownIds(page)).toEqual(before);
  }

  // No design-time bars and no coverage table.
  await expect(view.locator('[data-spec-id="WID-081"], [data-spec-id="WID-083"], [data-spec-id="WID-088"], [data-testid="coverage-matrix"], [data-testid="coverage-workspace"]')).toHaveCount(0);
  await expect(page.locator('.error-state, [role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]')).toHaveCount(0);

  const path = testInfo.outputPath("run-image-trace-confirmations.png");
  await page.screenshot({ path });
  await testInfo.attach("run-image-trace-confirmations", { path, contentType: "image/png" });
  expect(consoleErrors, "no console error").toEqual([]);
});

test("narrowing the window removes sign a and keeps sign b @run-trace-window", async ({ page }) => {
  await stubLog(page);
  await openTrace(page, { window: "24h" });
  await expect(row(page, A).getByTestId("run-confirmation-events")).toHaveText("1");
  await expect(row(page, B).getByTestId("run-confirmation-accepted")).toHaveText("passed");

  await openTrace(page, { window: "1h" });
  // Sign (a) is gone (A's event is 3 h old); sign (b) of B stays.
  await expect(row(page, A)).toHaveAttribute("data-confirmed", "false");
  await expect(row(page, A).getByTestId("run-confirmation-events")).toHaveText("—");
  await expect(row(page, B).getByTestId("run-confirmation-accepted")).toHaveText("passed");
});

/** @implements WID-098 — each sign is its own marker on the row; sign (b) reaches its evidence. */
test("each row shows only its own sign marker @run-trace-signs", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (m) => m.type() === "error" && consoleErrors.push(m.text()));
  page.on("pageerror", (e) => consoleErrors.push(e.message));
  await stubLog(page);
  await openTrace(page, { window: "24h" });

  const signsOf = (id: string): Promise<string[]> =>
    row(page, id).getByTestId("run-confirmation-sign").evaluateAll((ms) => ms.map((m) => m.getAttribute("data-sign") ?? ""));
  // A has stored events only, B a passed live acceptance only.
  await expect.poll(() => signsOf(A)).toEqual(["events"]);
  await expect.poll(() => signsOf(B)).toEqual(["accepted"]);
  await expect(row(page, A).getByTestId("run-confirmation-run-link")).toHaveCount(0);
  await expect(row(page, B).getByTestId("run-confirmation-run-link")).toHaveAttribute("href", /element=RUN-B/);

  await expect(page.locator('.error-state, [role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]')).toHaveCount(0);
  const path = testInfo.outputPath("run-trace-signs.png");
  await page.screenshot({ path });
  await testInfo.attach("run-trace-signs", { path, contentType: "image/png" });
  expect(consoleErrors, "no console error").toEqual([]);
});

test("sign filter keeps one sign @run-trace-filter", async ({ page }) => {
  await stubLog(page);
  await openTrace(page, { window: "24h" });
  await expect(row(page, A)).toBeVisible();
  await expect(row(page, B)).toBeVisible();

  // «acceptance» only: A, which has just events, drops out.
  await filter(page, "events").uncheck();
  await expect(row(page, A)).toHaveCount(0);
  await expect(row(page, B)).toBeVisible();

  // «has events» only: the opposite.
  await filter(page, "events").check();
  await filter(page, "accepted").uncheck();
  await expect(row(page, A)).toBeVisible();
  await expect(row(page, B)).toHaveCount(0);
});
