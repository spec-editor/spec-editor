import { expect, type Page, type TestInfo } from "@playwright/test";
import { test } from "./console-guard.js";
import { readPorts } from "./helpers.js";

/**
 * Browser coverage of COM-515. MCP is controlled at the network boundary;
 * a controllable EventSource feeds the production journal_event listener.
 * The screenshot hook is [data-view-card-id][data-element-id].
 * @implements COM-515
 * @implements WID-080
 * @implements CON-152
 */
const CARD = '[data-view-card-id][data-element-id="HLS-006"]';
type CardMode = "ok" | "error" | "hang" | "not-found";

async function stubCards(page: Page, mode: CardMode = "ok", jitter = false) {
  const calls: Array<{ tool: string; element?: string; window?: string; at: number }> = [];
  let currentMode = mode;
  let holdNext = false;
  let release: (() => void) | undefined;
  await page.addInitScript((port) => {
    (window as any).__SPEC_EDITOR_MCP_PORT__ = port;
    const sources: EventTarget[] = [];
    (window as any).__cardSources = sources;
    class ControlledEventSource extends EventTarget {
      constructor(_url: string) { super(); sources.push(this); }
      close() { sources.splice(sources.indexOf(this), 1); }
    }
    (window as any).EventSource = ControlledEventSource;
  }, readPorts().mcpPort);
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    if (body?.method !== "tools/call") return route.fallback();
    const tool = body.params?.name;
    const element = body.params?.arguments?.element_id;
    calls.push({ tool, element, window: body.params?.arguments?.window, at: Date.now() });
    if (tool !== "load_card") return route.fallback();
    const responseMode = currentMode;
    if (responseMode === "hang") {
      // Aborted when the card's deadline expires. No answer is delivered.
      await new Promise<void>((resolve) => route.request().response().then(() => resolve()).catch(() => resolve()));
      return;
    }
    const version = calls.filter((c) => c.tool === "load_card" && c.element === element).length;
    if (holdNext) {
      holdNext = false;
      await new Promise<void>((resolve) => { release = resolve; });
    }
    if (jitter) await new Promise((resolve) => setTimeout(resolve, version % 2 ? 240 : 40));
    const data = responseMode === "not-found"
      ? { error: `Element '${element}' not found`, error_code: "element_not_found" }
      : {
        available: true, element_id: element, title: `Card version ${version}`,
        content: "Aggregate card body", status: "confirmed", element_type: "scenario",
        own: { plan: null, tasks: [], verify: [], deploy: null },
      };
    const result = responseMode === "error"
      ? { isError: true, content: [{ type: "text", text: "delivery_state: source unavailable" }] }
      : { content: [{ type: "text", text: JSON.stringify(data) }] };
    await route.fulfill({ contentType: "application/json", body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result }) });
  });
  return {
    calls,
    recover: () => { currentMode = "ok"; },
    fail: (mode: "error" | "hang") => { currentMode = mode; },
    holdNext: () => { holdNext = true; },
    release: () => { release?.(); release = undefined; },
    emit: (elements: string[]) => page.evaluate((ids) => {
      for (const source of (window as any).__cardSources) {
        source.dispatchEvent(new MessageEvent("journal_event", {
          data: JSON.stringify({ seq: 1, kind: "task/done", ts: new Date().toISOString(), elements: ids }),
        }));
      }
    }, elements),
  };
}

async function open(page: Page) {
  await page.goto(`${readPorts().baseUrl}?element=HLS-006&time=design&media=text&window=24h`);
  await expect(page.locator(CARD)).toBeVisible();
}

async function screenshotCard(page: Page, testInfo: TestInfo, name: string) {
  const path = testInfo.outputPath(name);
  await page.locator(CARD).screenshot({ path });
  await testInfo.attach(name, { path, contentType: "image/png" });
}

for (const outcome of ["error", "not-found", "hang"] as const) {
  test(`S28 a journal update during ${outcome} is read after the request settles @view-card @view-card-sse`, async ({ page }, testInfo) => {
    const stub = await stubCards(page, outcome);
    if (outcome !== "hang") stub.holdNext();
    await open(page);
    await expect.poll(() => stub.calls.filter((c) => c.tool === "load_card").length).toBe(1);
    stub.recover();
    await stub.emit(["HLS-006"]);
    // The coalesced event must reach the card while its first read is pending.
    await page.waitForTimeout(600);
    if (outcome !== "hang") stub.release();
    await expect(page.locator(CARD)).toContainText("Aggregate card body", { timeout: 4000 });
    await expect(page.locator(CARD).locator('[data-testid="design-section-skeleton"]')).toHaveCount(0);
    expect(stub.calls.filter((c) => c.tool === "load_card")).toHaveLength(2);
    await screenshotCard(page, testInfo, `view-card-${outcome}-journal-recovery.png`);
  });
}

test("S28 single aggregate and one batched lineage load @view-card @view-card-load", async ({ page }, testInfo) => {
  const stub = await stubCards(page);
  await open(page);
  await expect(page.locator(CARD)).toContainText("Aggregate card body");
  await expect(page.locator('[data-testid="lineage-children"] [data-testid="lineage-row"]')).toHaveCount(9);
  await expect(page.locator('[data-view-card-id]')).toHaveCount(1);
  // A child's event must not fetch its card or reload the selected parent.
  await stub.emit(["DSC-029"]);
  await page.waitForTimeout(600);
  expect(stub.calls.filter((c) => c.tool === "load_card")).toHaveLength(1);
  expect(stub.calls.filter((c) => c.tool === "element_view")).toHaveLength(0);
  expect(stub.calls.filter((c) => c.tool === "list_all_elements")).toHaveLength(1);
  await screenshotCard(page, testInfo, "view-card-aggregate.png");
});

test("S28 lineage refreshes its batch only for named events, at most twice per second @view-card @view-card-sse", async ({ page }, testInfo) => {
  const stub = await stubCards(page);
  let reads = 0;
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    if (body?.method !== "tools/call" || body.params?.name !== "list_all_elements") return route.fallback();
    const version = ++reads;
    // Alternating response latency also checks publication spacing.
    await new Promise((resolve) => setTimeout(resolve, version % 2 ? 240 : 40));
    const data = { elements: [
      { id: "HLS-006", aspect: "behavior", element_type: "scenario", title: "Parent", status: "confirmed", children: ["DSC-029", "DSC-030"] },
      ...["DSC-029", "DSC-030"].map((id) => ({
        id, parent: "HLS-006", aspect: "behavior", element_type: "step", status: "confirmed", title: `Child version ${version}`,
      })),
    ] };
    await route.fulfill({ contentType: "application/json", body: JSON.stringify({
      jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify(data) }] },
    }) });
  });
  await open(page);
  const children = page.getByTestId("lineage-children").getByTestId("lineage-row");
  await expect(children).toHaveCount(2);
  await expect(children.first()).toContainText("Child version 1");
  await stub.emit(["DSC-029", "OTHER-1"]);
  await page.waitForTimeout(600);
  expect(reads).toBe(1);
  await page.evaluate(() => {
    (window as any).__lineageRedraws = [];
    const child = document.querySelector('[data-testid="lineage-children"] [data-testid="lineage-row"]')!;
    new MutationObserver(() => (window as any).__lineageRedraws.push(performance.now()))
      .observe(child, { childList: true, subtree: true, characterData: true });
  });
  for (let i = 0; i < 30; i++) {
    await stub.emit(["HLS-006"]);
    await page.waitForTimeout(100);
  }
  await page.waitForTimeout(1000);
  await expect(children).toHaveCount(2);
  await expect(children.first()).toContainText(`Child version ${reads}`);
  const redraws = await page.evaluate(() => (window as any).__lineageRedraws as number[]);
  expect(redraws.length).toBeGreaterThanOrEqual(2);
  expect(reads).toBe(redraws.length + 1);
  for (const start of redraws) {
    expect(redraws.filter((at) => at >= start && at < start + 990).length).toBeLessThanOrEqual(2);
  }
  await expect(page.getByTestId("lineage-panel").locator(".spinner")).toHaveCount(0);
  expect(stub.calls.filter((c) => c.tool === "element_view")).toHaveLength(0);
  const path = testInfo.outputPath("view-card-lineage-sse.png");
  await page.getByTestId("lineage-panel").screenshot({ path });
  await testInfo.attach("view-card-lineage-sse", { path, contentType: "image/png" });
});

for (const outcome of ["ok", "error", "hang"] as const) {
  test(`S28 an update during a lineage ${outcome} read refreshes the batch after settling @view-card @view-card-sse`, async ({ page }) => {
    const stub = await stubCards(page);
    let reads = 0;
    let release: (() => void) | undefined;
    await page.route("**/mcp", async (route) => {
      const body = route.request().postDataJSON();
      if (body?.method !== "tools/call" || body.params?.name !== "list_all_elements") return route.fallback();
      if (++reads > 1) return route.fallback();
      await new Promise<void>((resolve) => { release = resolve; });
      const result = outcome === "error"
        ? { isError: true, content: [{ type: "text", text: "summary source unavailable" }] }
        : { content: [{ type: "text", text: JSON.stringify({ elements: [] }) }] };
      await route.fulfill({ contentType: "application/json", body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result }) });
    });
    await open(page);
    await expect.poll(() => reads).toBe(1);
    await stub.emit(["HLS-006"]);
    await page.waitForTimeout(600);
    if (outcome !== "hang") release!();
    const lineage = page.getByTestId("lineage-panel");
    // A hung read settles only at the 3 s client deadline; the kept update then
    // waits the 500 ms refresh spacing and one real batch read.
    const settled = outcome === "hang" ? 8000 : 4000;
    await expect(lineage.getByTestId("lineage-children").getByTestId("lineage-row")).toHaveCount(9, { timeout: settled });
    expect(reads).toBe(2);
    await expect(lineage.locator(".spinner, .error-state")).toHaveCount(0);
    if (outcome === "hang") {
      release!();
      await page.waitForTimeout(100);
      await expect(lineage.getByTestId("lineage-children").getByTestId("lineage-row")).toHaveCount(9);
    }
    await expect(page.locator(CARD)).toContainText("Aggregate card body");
  });
}

for (const mode of ["error", "json-error", "hang"] as const) {
  test(`S28 lineage source ${mode} leaves the card visible and retries the batch @view-card @view-card-error`, async ({ page }, testInfo) => {
    const stub = await stubCards(page);
    let recovered = false;
    let reads = 0;
    let release: (() => Promise<void>) | undefined;
    await page.route("**/mcp", async (route) => {
      const body = route.request().postDataJSON();
      if (body?.method !== "tools/call" || body.params?.name !== "list_all_elements") return route.fallback();
      reads++;
      if (recovered) return route.fallback();
      if (mode === "hang") {
        // Keep the old shared request pending past the local deadline. Once
        // retried, release it with stale rows to verify they cannot replace
        // the successful batch. No other reader's request is cancelled.
        await new Promise<void>((resolve) => {
          release = async () => {
            await route.fulfill({ contentType: "application/json", body: JSON.stringify({
              jsonrpc: "2.0", id: body.id,
              result: { content: [{ type: "text", text: JSON.stringify({ elements: [] }) }] },
            }) });
            resolve();
          };
        });
        return;
      }
      const result = mode === "error"
        ? { isError: true, content: [{ type: "text", text: "tree source unavailable" }] }
        : { content: [{ type: "text", text: JSON.stringify({ error: "tree source unavailable" }) }] };
      await route.fulfill({ contentType: "application/json", body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result }) });
    });
    await open(page);
    await expect(page.locator(CARD)).toContainText("Aggregate card body");
    const lineage = page.getByTestId("lineage-panel");
    await expect(lineage.locator(".error-state")).toContainText("list_all_elements", { timeout: 4000 });
    await expect(lineage.locator(".spinner")).toHaveCount(0);
    const screenshot = testInfo.outputPath(`view-card-lineage-${mode}.png`);
    await lineage.screenshot({ path: screenshot });
    await testInfo.attach(`view-card-lineage-${mode}`, { path: screenshot, contentType: "image/png" });
    recovered = true;
    await lineage.locator(".error-state button").click();
    await expect(lineage.getByTestId("lineage-children").getByTestId("lineage-row")).toHaveCount(9);
    await release?.();
    if (mode === "hang") await page.waitForTimeout(100);
    await expect(lineage.getByTestId("lineage-children").getByTestId("lineage-row")).toHaveCount(9);
    expect(reads).toBe(2);
    expect(stub.calls.filter((c) => c.tool === "load_card")).toHaveLength(1);
    expect(stub.calls.filter((c) => c.tool === "element_view")).toHaveLength(0);
  });
}

test("S28 every timed-out lineage retry starts a fresh batch @view-card @view-card-error", async ({ page }, testInfo) => {
  const stub = await stubCards(page);
  const release: Array<() => Promise<void>> = [];
  let reads = 0;
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    if (body?.method !== "tools/call" || body.params?.name !== "list_all_elements") return route.fallback();
    if (++reads > 2) return route.fallback();
    // Keep both expired batches pending until a third call has succeeded.
    await new Promise<void>((resolve) => {
      release.push(async () => {
        await route.fulfill({ contentType: "application/json", body: JSON.stringify({
          jsonrpc: "2.0", id: body.id,
          result: { content: [{ type: "text", text: JSON.stringify({ elements: [] }) }] },
        }) });
        resolve();
      });
    });
  });
  await open(page);
  const lineage = page.getByTestId("lineage-panel");
  for (let attempt = 0; attempt < 2; attempt++) {
    await expect(page.locator(CARD)).toContainText("Aggregate card body");
    await expect(lineage.locator(".error-state")).toContainText("list_all_elements", { timeout: 4000 });
    await expect(lineage.locator(".spinner")).toHaveCount(0);
    await lineage.locator(".error-state button").click();
    await expect.poll(() => reads).toBe(attempt + 2);
  }
  await expect(lineage.getByTestId("lineage-children").getByTestId("lineage-row")).toHaveCount(9);
  for (const finish of release) await finish();
  await page.waitForTimeout(100);
  await expect(lineage.getByTestId("lineage-children").getByTestId("lineage-row")).toHaveCount(9);
  expect(reads).toBe(3);
  expect(stub.calls.filter((c) => c.tool === "load_card")).toHaveLength(1);
  expect(stub.calls.filter((c) => c.tool === "element_view")).toHaveLength(0);
  await screenshotCard(page, testInfo, "view-card-repeated-lineage-timeout.png");
});

for (const mode of ["error", "hang"] as const) {
  test(`S28 ${mode} names its source, leaves lineage usable and retries @view-card @view-card-error`, async ({ page }, testInfo) => {
    const stub = await stubCards(page, mode);
    await open(page);
    const card = page.locator(CARD);
    const message = card.getByTestId("screen-read-message");
    await expect(message).toContainText("load_card(HLS-006)", { timeout: 4000 });
    await expect(card).toHaveAttribute("data-view-card-state", "error");
    if (mode === "error") await expect(card).toContainText("delivery_state");
    await expect(page.locator('[data-testid="lineage-children"] [data-testid="lineage-row"]')).toHaveCount(9);
    // The failure is confined to this card: no error outside it, no skeleton left anywhere.
    await expect(page.getByTestId("screen-read-message")).toHaveCount(1);
    await expect(page.getByTestId("design-section-error")).toHaveCount(0);
    await expect(page.getByTestId("lineage-panel").locator(".error-state, .spinner")).toHaveCount(0);
    await expect(page.getByTestId("design-section-skeleton")).toHaveCount(0);
    await screenshotCard(page, testInfo, `view-card-${mode}.png`);
    stub.recover();
    await message.getByRole("button", { name: "Retry", exact: true }).click();
    await expect(card).toContainText("Aggregate card body");
    await expect(card).toHaveAttribute("data-view-card-state", "ready");
    await expect(card.getByTestId("design-section-error")).toHaveCount(0);
    await expect(message).toHaveCount(0);
    await expect(card.getByTestId("design-section-skeleton")).toHaveCount(0);
    expect(stub.calls.filter((c) => c.tool === "load_card")).toHaveLength(2);
    await screenshotCard(page, testInfo, `view-card-${mode}-retried.png`);
  });
}

test("S28 an initially failed card keeps its error and retry visible during SSE refresh @view-card @view-card-error", async ({ page }) => {
  const stub = await stubCards(page, "error", true);
  await open(page);
  const card = page.locator(CARD);
  const message = card.getByTestId("screen-read-message");
  await expect(message).toContainText("delivery_state");
  await page.evaluate(() => {
    (window as any).__cardErrorDisappearances = 0;
    const card = document.querySelector('[data-view-card-id][data-element-id="HLS-006"]')!;
    new MutationObserver(() => {
      if (!card.querySelector('[data-testid="screen-read-message"]')) {
        (window as any).__cardErrorDisappearances++;
      }
    }).observe(card, { childList: true, subtree: true });
  });
  await stub.emit(["HLS-006"]);
  await expect(message).toContainText("Attempts: 2");
  expect(await page.evaluate(() => (window as any).__cardErrorDisappearances)).toBe(0);
  await expect(message.getByRole("button", { name: "Retry", exact: true })).toBeVisible();
  await expect(card.getByTestId("design-section-retry")).toHaveCount(0);
  stub.recover();
  // Recovery arrives on the card's own retry timer, without another click.
  await expect(card).toContainText("Aggregate card body");
  await expect(message).toHaveCount(0);
});

for (const mode of ["error", "hang"] as const) {
  test(`S28 repeated ${mode} retries retain the aggregate marked updating @view-card @view-card-retry`, async ({ page }, testInfo) => {
    const stub = await stubCards(page);
    await open(page);
    const card = page.locator(CARD);
    await expect(card).toHaveAttribute("data-spec-id", "WID-080");
    await expect(card.getByTestId("design-header-title")).toHaveText("Card version 1");
    stub.fail(mode);
    await stub.emit(["HLS-006"]);
    const message = card.getByTestId("screen-read-message");
    await expect(message).toContainText("Attempts: 1", { timeout: 4000 });
    await message.getByRole("button", { name: "Retry", exact: true }).click();
    await expect(message).toContainText("Attempts: 2", { timeout: 4000 });
    await expect(card.getByRole("alert")).toHaveCount(1);
    await expect(card.getByTestId("design-header-title")).toHaveText("Card version 1");

    stub.recover();
    stub.holdNext();
    await message.getByRole("button", { name: "Retry", exact: true }).click();
    await expect.poll(() => stub.calls.filter((c) => c.tool === "load_card").length).toBe(4);
    await expect(card).toHaveAttribute("data-view-card-state", "updating");
    await expect(card.locator(".view-card-updating")).toHaveText("updating…");
    await expect(card.getByTestId("design-header-title")).toHaveText("Card version 1");
    await expect(card.getByTestId("design-section-skeleton")).toHaveCount(0);
    await expect(card.getByRole("alert")).toHaveCount(1);
    await screenshotCard(page, testInfo, `view-card-${mode}-updating.png`);
    stub.release();
    await expect(card.getByTestId("design-header-title")).toHaveText("Card version 4");
    await expect(card).toHaveAttribute("data-view-card-state", "ready");
    await expect(message).toHaveCount(0);
    await expect(card.locator(".view-card-updating")).toHaveCount(0);
    expect(stub.calls.filter((c) => c.tool === "load_card")).toHaveLength(4);
  });
}

for (const mode of ["error", "json-error", "hang"] as const) {
  test(`S28 Code source ${mode} recovers automatically without reloading the aggregate @view-card @view-card-error`, async ({ page }, testInfo) => {
    const stub = await stubCards(page);
    let recovered = false;
    let reads = 0;
    await page.route("**/mcp", async (route) => {
      const body = route.request().postDataJSON();
      if (body?.method !== "tools/call" || body.params?.name !== "code_bindings") return route.fallback();
      reads++;
      if (!recovered && mode === "hang") {
        await route.request().response().catch(() => null);
        return;
      }
      const data = !recovered && mode === "json-error"
        ? { error: "code index unavailable" }
        : { bindings: [{ element_id: "HLS-006", path: "src/card.py", line: 42 }] };
      const result = !recovered && mode === "error"
        ? { isError: true, content: [{ type: "text", text: "code index unavailable" }] }
        : { content: [{ type: "text", text: JSON.stringify(data) }] };
      await route.fulfill({ contentType: "application/json", body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result }) });
    });
    await open(page);
    const card = page.locator(CARD);
    const code = card.getByTestId("design-code");
    await expect(card).toContainText("Aggregate card body");
    await expect.poll(() => reads).toBe(1);
    await expect(card.getByTestId("design-section-error")).toHaveCount(0);
    await expect(card.getByTestId("design-section-retry")).toHaveCount(0);
    await expect(page.locator('[data-testid="lineage-children"] [data-testid="lineage-row"]')).toHaveCount(9);
    await screenshotCard(page, testInfo, `view-card-code-${mode}.png`);
    recovered = true;
    await expect(code.getByTestId("code-row")).toContainText("src/card.py:42");
    await expect(card.getByTestId("design-section-error")).toHaveCount(0);
    await expect(card.getByTestId("design-section-skeleton")).toHaveCount(0);
    expect(reads).toBe(2);
    expect(stub.calls.filter((c) => c.tool === "load_card")).toHaveLength(1);
  });
}

test("S28 a changed observation window has its own deadline and retry @view-card @view-card-load", async ({ page }, testInfo) => {
  const stub = await stubCards(page);
  await open(page);
  await expect(page.locator(CARD)).toContainText("Aggregate card body");
  stub.holdNext();
  await page.evaluate(() => {
    const address = new URL(window.location.href);
    address.searchParams.set("window", "7d");
    window.history.pushState({}, "", address);
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
  const card = page.locator(CARD);
  await expect.poll(() => stub.calls.filter((c) => c.tool === "load_card").length).toBe(2);
  await expect(card).not.toContainText("Aggregate card body");
  const message = card.getByTestId("screen-read-message");
  await expect(message).toContainText("load_card(HLS-006)", { timeout: 4000 });
  await message.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(card.getByTestId("design-header-title")).toHaveText("Card version 3");
  // The expired request must not replace the retry's newer aggregate.
  stub.release();
  await page.waitForTimeout(100);
  await expect(card.getByTestId("design-header-title")).toHaveText("Card version 3");
  expect(stub.calls.filter((c) => c.tool === "load_card")).toHaveLength(3);
  expect(stub.calls.filter((c) => c.tool === "load_card").map((c) => c.window)).toEqual(["24h", "7d", "7d"]);
  await screenshotCard(page, testInfo, "view-card-window-retry.png");
});

for (const jitter of [false, true]) {
  test(`S28 SSE updates only affected elements, at most two body redraws per second${jitter ? " with network jitter" : ""} @view-card @view-card-sse`, async ({ page }, testInfo) => {
    const stub = await stubCards(page, "ok", jitter);
    await open(page);
    const title = page.locator(CARD).locator('[data-testid="design-header-title"]');
    await expect(title).toHaveText("Card version 1");
    await stub.emit(["OTHER-1"]);
    await page.waitForTimeout(600);
    expect(stub.calls.filter((c) => c.tool === "load_card")).toHaveLength(1);
    await page.evaluate(() => {
      const redraws: number[] = [];
      (window as any).__cardRedraws = redraws;
      const title = document.querySelector('[data-testid="design-header-title"]')!;
      new MutationObserver(() => redraws.push(performance.now())).observe(title, { childList: true, subtree: true, characterData: true });
    });
    for (let i = 0; i < 50; i++) {
      await stub.emit(["HLS-006"]);
      await page.waitForTimeout(100);
    }
    await page.waitForTimeout(600);
    const readRedraws = () => page.evaluate(() => (window as any).__cardRedraws as number[]);
    const early = await readRedraws();
    expect(early.length).toBeGreaterThanOrEqual(2);
    expect(early.length).toBeLessThanOrEqual(11);
    // The last events leave one trailing read whose publication waits up to
    // 500 ms after the previous one, so it can still be under way here (REQ-239:
    // 12 reads, 10 redraws under jitter). Once it settles, every read is published.
    await expect.poll(async () => stub.calls.filter((c) => c.tool === "load_card").length - (await readRedraws()).length).toBe(1);
    const redraws = await readRedraws();
    for (const start of redraws) {
      expect(redraws.filter((at) => at >= start && at < start + 990).length).toBeLessThanOrEqual(2);
    }
    await screenshotCard(page, testInfo, `view-card-sse${jitter ? "-jitter" : ""}.png`);
  });
}
