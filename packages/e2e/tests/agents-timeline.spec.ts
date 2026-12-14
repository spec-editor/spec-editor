import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { expect, type Page, type Request } from "@playwright/test";
import { pythonBin, REPO_ROOT } from "../stand.js";
import { test } from "./console-guard.js";
import { openElementViewByUrl, readPorts, step, uiLabel } from "./helpers.js";

/** Opens design × dynamic with nothing selected and chooses the tab «Agents». */
async function openAgentsTab(page: Page, window = "24h"): Promise<void> {
  await openElementViewByUrl(page, { time: "design", media: "dynamic", window });
  const agentsTab = page.getByRole("tab", { name: "Agents" }).or(page.getByRole("button", { name: "Agents" }));
  await agentsTab.first().click();
}

/**
 * Agents Timeline — the "Agents" tab of the Design × Dynamic cell opens the
 * Timeline screen (SCR-010) and keeps the page address.
 *
 * @implements SCR-010
 */
test("agents timeline: ?time=design&media=dynamic opens the Timeline screen @agents-timeline", async ({ page }) => {
  await openAgentsTab(page);
  await step(page, null, "Agents tab selected");

  await expect(page.locator('[data-spec-id="SCR-010"]').first()).toBeVisible({ timeout: 15_000 });
  expect(page.url()).toContain("time=design");
  expect(page.url()).toContain("media=dynamic");
});

/**
 * One lane per environment, per delivery source and per agent session; runs
 * are capsules. The 8-week window also takes in the fixture's older runs.
 *
 * @implements WID-038
 */
test("Agents timeline lanes per agent session @agents-timeline-lanes", async ({ page }) => {
  await openAgentsTab(page, "8w");
  await expect(page.locator('[data-spec-id="WID-038"]').first()).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId("timeline-capsule").first()).toBeVisible();
  await expect(page.locator('.timeline-lane-row[data-lane-kind="agent-session"]').first()).toBeVisible();
  // Capsules never carry a browser title — the hover card replaces it (WID-041).
  expect(await page.locator(".timeline-capsule[title]").count()).toBe(0);
  await step(page, null, "Agents timeline lanes");
});

/**
 * Hovering a run capsule shows the details card; clicking it pins the panel
 * with the run's log, changes, cost and model and links into Deliver.
 *
 * @implements WID-041
 * @implements WID-117
 */
test("clicking a run capsule shows run details @agents-timeline-run-details", async ({ page }) => {
  const errors = watchConsoleErrors(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await openAgentsTab(page);
  const capsule = page.locator('.timeline-capsule[aria-label="Triage checkout timeout"]').first();
  await expect(capsule).toBeVisible({ timeout: 15_000 });

  await capsule.hover();
  await expect(page.locator(".timeline-details-card[role=tooltip]")).toBeVisible();

  await capsule.click();
  const panel = page.locator(".timeline-details-panel");
  await expect(panel).toBeVisible();
  const details = panel.locator(".timeline-run-details");
  await expect(details.locator('[data-section="log"]')).toContainText("run/start");
  await expect(details.locator('[data-section="changes"]')).toContainText("SRC-BUG-1");
  await expect(details.locator('[data-section="cost"]')).toContainText("$0.12");
  await expect(details.locator('[data-section="model"]')).toBeVisible();
  await expect(panel.locator(".timeline-details-panel-link").first()).toHaveAttribute("href", /view=delivery/);
  await expectNoRunDetailsErrors(page, errors);
  await step(page, null, "Run details");
});

/**
 * The hover card of a run capsule shows one `label: value` line per field that
 * applies to the run, the lines are visibly separated, and every label is the
 * UI text catalog entry; a click shows the run's log, changes, cost and model.
 *
 * @implements WID-041
 */
test("run capsule hover card shows one catalog-labelled line per field @agents-timeline-hover-card-fields", async ({ page }, testInfo) => {
  const errors = watchConsoleErrors(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await openAgentsTab(page);
  const capsule = page.locator('.timeline-capsule[aria-label="Triage checkout timeout"]').first();
  await expect(capsule).toBeVisible({ timeout: 15_000 });

  await capsule.hover();
  const card = page.locator(".timeline-details-card[role=tooltip]");
  await expect(card).toBeVisible();
  await expect(card.locator("[title]")).toHaveCount(0);

  const expected = [
    "timelineDetailType",
    "timelineDetailElementId",
    "timelineDetailRole",
    "timelineDetailDuration",
    "timelineDetailOutcome",
    "timelineDetailCost",
  ].map(uiLabel);
  const rows = card.locator(".timeline-details-card-row");
  await expect(card.locator(".timeline-details-card-label")).toHaveText(expected);
  const valueOf = (label: string) =>
    rows.filter({ has: page.locator(".timeline-details-card-label", { hasText: label }) }).locator(".timeline-details-card-value");
  await expect(valueOf(uiLabel("timelineDetailElementId"))).toContainText("SRC-BUG-1");
  await expect(valueOf(uiLabel("timelineDetailRole"))).toHaveText("analyst");
  await expect(valueOf(uiLabel("timelineDetailCost"))).toHaveText("$0.12");

  // Each row reads "label: value" and sits on its own line, separated from the
  // previous one by a visible rule.
  const layout = await rows.evaluateAll((els) => els.map((el) => {
    const box = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    const label = el.querySelector(".timeline-details-card-label")!;
    const colon = getComputedStyle(label, "::after").content.replace(/^["']|["']$/g, "");
    const value = el.querySelector(".timeline-details-card-value")?.textContent ?? "";
    return {
      text: `${label.textContent}${colon === "none" ? "" : colon} ${value}`.replace(/\s+/g, " ").trim(),
      top: box.top,
      bottom: box.bottom,
      borderTop: parseFloat(style.borderTopWidth),
      borderColor: style.borderTopColor,
    };
  }));
  await testInfo.attach("hover-card-fields", { body: JSON.stringify(layout, null, 2), contentType: "application/json" });
  await testInfo.attach("hover-card-fields", { body: await page.screenshot(), contentType: "image/png" });
  expect(layout).toHaveLength(expected.length);
  layout.forEach((row, i) => {
    expect(row.text).toMatch(new RegExp(`^${expected[i]}: \\S`));
    if (i === 0) return;
    expect(row.top).toBeGreaterThanOrEqual(layout[i - 1].bottom - 0.5);
    expect(row.borderTop).toBeGreaterThan(0);
    expect(row.borderColor).not.toBe("rgba(0, 0, 0, 0)");
  });
  await step(page, null, "Hover card fields");

  await capsule.click();
  const details = page.locator(".timeline-details-panel .timeline-run-details");
  await expect(details.locator('[data-section="log"]')).toContainText("run/start");
  await expect(details.locator('[data-section="changes"]')).toContainText("SRC-BUG-1");
  await expect(details.locator('[data-section="cost"]')).toContainText("$0.12");
  await expect(details.locator('[data-section="model"]')).toBeVisible();
  expect(errors, "console errors on hover and click").toEqual([]);
});

/**
 * Only agent runs are drawn: an item without a start time is not a timeline
 * item, so there is no «No time» bucket on the Agents tab.
 *
 * @implements SCR-010
 */
test("no No time bucket on the Agents tab @agents-timeline-no-time", async ({ page }) => {
  await openAgentsTab(page);
  await expect(page.getByTestId("timeline-capsule").first()).toBeVisible({ timeout: 15_000 });
  await expect(page.locator(".timeline-screen-no-time")).toHaveCount(0);
  await expect(page.getByText(/No time \(\d+\)/)).toHaveCount(0);
  await step(page, null, "No time bucket absent");
});

/**
 * design × dynamic offers the tab «Agents»; its timeline shows run capsules,
 * a click shows the run's log, and a selected element narrows the runs to its
 * own and its descendants'.
 *
 * @implements SCR-010
 */
test("design dynamic offers the Agents timeline @agents-timeline", async ({ page }) => {
  await openElementViewByUrl(page, { time: "design", media: "dynamic" });
  const agentsTab = page.getByRole("tab", { name: "Agents" }).or(page.getByRole("button", { name: "Agents" }));
  await expect(agentsTab.first()).toBeVisible({ timeout: 15_000 });
  await agentsTab.first().click();

  const capsules = page.getByTestId("timeline-capsule");
  await expect(capsules.first()).toBeVisible({ timeout: 15_000 });
  const total = await capsules.count();
  expect(total).toBeGreaterThanOrEqual(1);

  await page.locator('.timeline-capsule[aria-label="Triage checkout timeout"]').first().click();
  await expect(page.locator(".timeline-run-details").locator('[data-section="log"]')).toContainText("run/start");

  await openElementViewByUrl(page, { elementId: "SRC-BUG-1", time: "design", media: "dynamic" });
  await agentsTab.first().click();
  await expect(capsules.first()).toBeVisible({ timeout: 15_000 });
  const scoped = await capsules.count();
  expect(scoped).toBeGreaterThanOrEqual(1);
  expect(scoped).toBeLessThanOrEqual(total);
  await step(page, null, "Agents timeline scoped to the selected element");
});

/**
 * The 7d window button writes window=7d to the URL and the axis starts at the
 * window start, so its first label is at least 6 days before now.
 *
 * @implements WID-040
 */
test("clicking 7d sets window=7d and the axis starts 6+ days back @agents-timeline-window-7d", async ({ page }) => {
  await openAgentsTab(page);
  await expect(page.locator('[data-spec-id="WID-040"]').first()).toBeVisible({ timeout: 15_000 });

  await page.getByRole("button", { name: "7d", exact: true }).click();
  await expect.poll(() => page.url()).toContain("window=7d");

  const firstLabel = page.locator(".timeline-axis-label").first();
  await expect(firstLabel).toBeVisible();
  const firstTime = Number(await firstLabel.getAttribute("data-time"));
  expect(Date.now() - firstTime).toBeGreaterThanOrEqual(6 * 24 * 3600 * 1000);
  await step(page, null, "7d window");
});

/**
 * The 24h/30d/All buttons write window=24h|30d|all to the URL, and the window
 * is restored from the URL on reload.
 *
 * @implements WID-040
 */
test("window buttons write window= to the URL and it is restored on reload @agents-timeline-window-url", async ({ page }) => {
  await openAgentsTab(page);
  await expect(page.locator('[data-spec-id="WID-040"]').first()).toBeVisible({ timeout: 15_000 });

  for (const [label, value] of [["30d", "30d"], ["All", "all"], ["24h", "24h"]] as const) {
    await page.getByRole("button", { name: label, exact: true }).click();
    await expect.poll(() => page.url()).toContain(`window=${value}`);
  }

  await page.getByRole("button", { name: "30d", exact: true }).click();
  await expect.poll(() => page.url()).toContain("window=30d");
  await page.reload();
  expect(page.url()).toContain("window=30d");
  await expect(page.locator('[data-spec-id="WID-040"]').first()).toBeVisible({ timeout: 15_000 });
  await step(page, null, "window restored from URL");
});

/**
 * The Prompt tab of the run details reads the transcript through
 * run_transcript_get and shows the system and user prompt verbatim.
 *
 * @implements CON-113
 */
test("run details Prompt tab shows the prompts verbatim @agents-timeline-prompt-tab", async ({ page }) => {
  await page.route("**/mcp", async (route) => {
    let body: { id?: number; params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "run_transcript_get") {
      await route.fallback();
      return;
    }
    const answer = {
      records: [
        { ts: "2026-10-06T10:00:00Z", prompt: { system: "You are a triage agent.", user: "Fix checkout timeout" } },
      ],
      count: 1,
    };
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify({ chunk: JSON.stringify(answer), next_offset: null }) }] },
      }),
    });
  });
  await openAgentsTab(page);
  const capsule = page.locator('.timeline-capsule[aria-label="Triage checkout timeout"]').first();
  await expect(capsule).toBeVisible({ timeout: 15_000 });
  await capsule.click();
  const details = page.locator(".timeline-details-panel .timeline-run-details");
  await details.getByRole("tab", { name: "Prompt" }).click();
  await expect(details.getByTestId("run-prompt-system")).toHaveText("You are a triage agent.");
  await expect(details.getByTestId("run-prompt-user")).toHaveText("Fix checkout timeout");
  await expect(details.getByRole("button", { name: "Copy" })).toBeVisible();
  await details.getByLabel("Search prompt").fill("checkout");
  await expect(details.getByTestId("run-prompt-hits")).toHaveText("1 found");
});

/**
 * A click on a run capsule opens the run's details in the right panel, with
 * the Full log and Prompt tabs, and they stay open until closed.
 *
 * @implements WID-117
 */
test("clicking a run capsule keeps the run details open in the right panel @agents-timeline-run-panel", async ({ page }) => {
  const errors = watchConsoleErrors(page);
  await openAgentsTab(page);
  const capsule = page.locator('.timeline-capsule[aria-label="Triage checkout timeout"]').first();
  await expect(capsule).toBeVisible({ timeout: 15_000 });
  await capsule.click();
  const panel = page.locator(".timeline-details-panel");
  const details = panel.locator('.timeline-run-details[data-spec-id="WID-117"]');
  await expect(details).toBeVisible();
  await expect(details.getByRole("tab", { name: "Full log" })).toBeVisible();
  await expect(details.getByRole("tab", { name: "Prompt" })).toBeVisible();
  await page.mouse.move(5, 5);
  await expect(details).toBeVisible();
  await expect(details.locator('[data-section="log"]')).toContainText("run/start");
  await expectNoRunDetailsErrors(page, errors);
  await step(page, null, "Run details panel");
  await panel.getByRole("button", { name: "Close details panel" }).click();
  await expect(panel).toHaveCount(0);
  expect(errors, "console and runtime errors").toEqual([]);
});

/**
 * With no run detail open the timeline fills the main column and no
 * active-account-name line is printed.
 *
 * @implements WID-125
 */
test("Agents timeline fills the main column and shows no account-name line @agents-timeline-fullwidth", async ({ page }) => {
  const accountName = "e2e-active-account";
  // Give the header a named account so absence cannot pass on empty metadata.
  // The timeline still renders the stand's real journal runs.
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    if (body?.method !== "tools/call" || body.params?.name !== "registry_get") {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: { content: [{ type: "text", text: JSON.stringify({
          memory_backend: "local",
          agents: [{ role: "analyst", team: "project", model: "fullwidth-test-model", busy: 1, total: 1, account_id: accountName }],
        }) }] },
      }),
    });
  });
  await page.setViewportSize({ width: 1440, height: 900 });
  await openAgentsTab(page);
  await expect(page).toHaveURL(/time=design&media=dynamic/);
  await expect(page.getByTestId("axis-view-timeline")).toHaveAttribute("aria-selected", "true");
  const mainColumn = page.locator(".main-column");
  // SCR-010 is on both the .agents-timeline wrapper and the inner .timeline-screen; the lanes are the inner one.
  const screen = mainColumn.locator('.timeline-screen[data-spec-id="SCR-010"]');
  const plot = screen.locator(".timeline-screen-plot");
  await expect(screen).toBeVisible({ timeout: 15_000 });
  const capsule = screen.locator('.timeline-capsule[aria-label="Triage checkout timeout"]').first();
  await expect(capsule).toBeVisible();
  await expect(page.getByTestId("pipeline-role-row")).toHaveText("analyst: 1/1 slots");

  const expectFullWidth = async () => {
    await expect(page.locator(".timeline-details-panel")).toHaveCount(0);
    await expect(page.locator(".view-card-slot")).toHaveCount(0);
    await expect(page.locator('[data-spec-id="CON-082"]')).toHaveCount(0);
    for (const [name, target] of [
      ["screen", screen],
      ["plot", plot],
      ["axis", plot.locator(".timeline-axis")],
      ["lanes", plot.locator(".timeline-lanes")],
    ] as const) {
      await expect(target).toBeVisible();
      // Compare to the shell column, not another possibly narrowed descendant.
      // Axis and lanes fill the plot's content area, inside its own padding.
      await expect.poll(async () => {
        const columnBox = await mainColumn.boundingBox();
        const targetBox = await target.boundingBox();
        if (!columnBox || !targetBox) return Infinity;
        const insets = name === "axis" || name === "lanes"
          ? await plot.evaluate((element) => {
            const style = getComputedStyle(element);
            return { left: parseFloat(style.paddingLeft), right: parseFloat(style.paddingRight) };
          })
          : { left: 0, right: 0 };
        const left = columnBox.x + insets.left;
        const right = columnBox.x + columnBox.width - insets.right;
        return Math.max(
          Math.abs(targetBox.width - (right - left)),
          Math.abs(targetBox.x - left),
          Math.abs(targetBox.x + targetBox.width - right),
        );
      }, { message: `Timeline ${name} must fill the main column within its plot padding (within 1 CSS px)` }).toBeLessThanOrEqual(1);
    }
    await expect(mainColumn.getByText(accountName, { exact: false })).toHaveCount(0);
    await expect(mainColumn.getByText(/active account/i)).toHaveCount(0);
  };

  await expectFullWidth();
  for (const width of [1280, 1920]) {
    await page.setViewportSize({ width, height: 900 });
    await expectFullWidth();
  }
  await capsule.click();
  // The details panel is a sibling of the .timeline-screen inside .agents-timeline-body (WID-125).
  const panel = page.locator(".timeline-details-panel");
  await expect(panel).toBeVisible();
  await panel.getByRole("button", { name: "Close details panel" }).click();
  await expectFullWidth();
  await step(page, null, "Agents timeline full width, no detail open");
});

/**
 * Cold navigation to Agents must render the diagram and pipeline content in
 * under 2 s. Measure complete MCP response bodies, including the JSON-RPC
 * envelope, and wait for every started tool call before checking the budget.
 * Record the first visible frame in the browser from navigation start, before
 * Playwright's navigation wait and polling can delay the observation.
 * No responses are mocked or warmed up by navigating to another screen.
 *
 * @implements REQ-214
 */
test("Agents renders within 2 s with bounded reads and no console errors @agents-screen-budget", async ({ page }, testInfo) => {
  const errors: string[] = [];
  const responses: Promise<void>[] = [];
  const pending = new Map<Request, string>();
  const sizes: Array<{ tool: string; bytes: number }> = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("request", (request) => {
    if (request.method() !== "POST" || new URL(request.url()).pathname !== "/mcp") return;
    const body = request.postDataJSON();
    if (body?.method === "tools/call") pending.set(request, body.params.name);
  });
  page.on("requestfailed", (request) => {
    const tool = pending.get(request);
    if (!tool) return;
    errors.push(`${tool}: ${request.failure()?.errorText}`);
    pending.delete(request);
  });
  page.on("response", (response) => {
    const request = response.request();
    const tool = pending.get(request);
    if (!tool) return;
    responses.push(response.body()
      .then((buffer) => {
        sizes.push({ tool, bytes: buffer.length });
        if (!response.ok()) errors.push(`${tool}: HTTP ${response.status()}`);
        const envelope = JSON.parse(buffer.toString("utf8"));
        if (envelope.error) errors.push(`${tool}: JSON-RPC error ${JSON.stringify(envelope.error)}`);
        if (envelope.result?.isError) errors.push(`${tool}: MCP error ${JSON.stringify(envelope.result.content)}`);
      })
      .catch((error) => { errors.push(`${tool}: ${String(error)}`); })
      .finally(() => { pending.delete(request); }));
  });
  const ports = readPorts();
  await page.addInitScript((mcpPort) => {
    const budgetWindow = window as typeof window & {
      __SPEC_EDITOR_MCP_PORT__: number;
      __agentsScreenFirstRenderMs?: number;
    };
    budgetWindow.__SPEC_EDITOR_MCP_PORT__ = mcpPort;
    const observeRender = () => {
      const screen = document.querySelector('.agents-timeline[data-spec-id="SCR-010"]');
      const selectors = [
        ".timeline-axis",
        ".timeline-capsule",
        '[data-testid="pipeline-role-row"]',
        '[data-testid="agents-pipeline-state"]:not([data-state="pending"])',
      ];
      if (selectors.every((selector) => {
        const element = screen?.querySelector(selector);
        const bounds = element?.getBoundingClientRect();
        return element?.checkVisibility() && bounds && bounds.width > 0 && bounds.height > 0;
      })) {
        budgetWindow.__agentsScreenFirstRenderMs = performance.now();
        return;
      }
      requestAnimationFrame(observeRender);
    };
    requestAnimationFrame(observeRender);
  }, ports.mcpPort);
  let firstRenderMs: number | undefined;
  try {
    await page.goto(`${ports.baseUrl}?time=design&media=dynamic&view=timeline&window=24h`, { waitUntil: "domcontentloaded" });
    const rendered = await page.waitForFunction(
      () => (window as typeof window & { __agentsScreenFirstRenderMs?: number }).__agentsScreenFirstRenderMs,
      undefined,
      { polling: "raf", timeout: 15_000 },
    );
    firstRenderMs = await rendered.jsonValue() as number;
    expect(firstRenderMs, "navigation to the visible Agents diagram and pipeline content (ms)").toBeLessThan(2_000);
    await expect(page.getByTestId("axis-view-timeline")).toHaveAttribute("aria-selected", "true");
    await expect(page.locator(".view-card-slot")).toHaveCount(0);
    await expect(page.locator(".timeline-details-panel, .agents-pipeline-side")).toHaveCount(0);
    await expect(page.getByText(/active account/i)).toHaveCount(0);
    const initialWidth = (await page.locator(".agents-timeline-body").boundingBox())!.width;
    expect((await page.locator(".timeline-screen-plot").boundingBox())!.width).toBeCloseTo(initialWidth, 0);

    await page.locator('.timeline-capsule[aria-label="Triage checkout timeout"]').first().click();
    const details = page.locator(".timeline-details-panel");
    await expect(details.locator('[data-section="log"]')).toContainText("run/start");
    await details.getByRole("button", { name: "Close details panel" }).click();
    await expect(details).toHaveCount(0);
    expect((await page.locator(".timeline-screen-plot").boundingBox())!.width).toBeCloseTo(initialWidth, 0);
    await expect(page.getByRole("textbox", { name: /^Filter .*elements/ })).toBeVisible();

    await expect.poll(() => [...pending.values()], { message: "every Agents tool response must finish" }).toEqual([]);
    await Promise.all(responses);
    expect(sizes.map(({ tool }) => tool)).toEqual(expect.arrayContaining(["journal_query", "registry_get", "list_all_elements", "pipeline_status"]));
    for (const { tool, bytes } of sizes) {
      expect(bytes, `${tool} response including its JSON-RPC envelope (bytes)`).toBeLessThanOrEqual(1_000_000);
    }
    expect(sizes.filter(({ tool }) => ["agent_health", "economy_get", "pool_records_get"].includes(tool))).toEqual([]);
    await expect(page.locator('.agents-timeline[data-spec-id="SCR-010"] .error-state, .timeline-run-details-error')).toHaveCount(0);
    expect(errors, "Agents console, runtime and tool transport errors").toEqual([]);
  } finally {
    await testInfo.attach("Agents screen budget", {
      body: JSON.stringify({ firstRenderMs, responses: sizes, pending: [...pending.values()], errors }, null, 2),
      contentType: "application/json",
    });
  }
});

/** Answers `journal_query` with the given pages (selected by `min_seq`); the rest goes on. */
async function mockJournalPages(page: Page, pageFor: (minSeq: number) => unknown): Promise<void> {
  await page.route("**/mcp", async (route) => {
    let body: { id?: number; params?: { name?: string; arguments?: { min_seq?: number } } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "journal_query" || (body.params.arguments as { kinds?: unknown })?.kinds === undefined) {
      await route.continue();
      return;
    }
    const answer = pageFor(body.params.arguments?.min_seq ?? 0);
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify(answer) }] } }),
    });
  });
}

/** Collects console and page errors of a test. */
function watchConsoleErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") errors.push(msg.text());
  });
  page.on("pageerror", (err) => errors.push(err.message));
  return errors;
}

/** The loaded run details raised no console error and show no error banner or notice. @implements WID-117 */
async function expectNoRunDetailsErrors(page: Page, errors: string[]): Promise<void> {
  await expect(page.locator('.error-state, .timeline-run-details-error, [data-testid="plugin-load-notices"]')).toHaveCount(0);
  expect(errors, "console and runtime errors").toEqual([]);
}

/**
 * A window whose pages cannot all be read says so and names the time the shown data starts from.
 *
 * @implements WID-139
 */
test("agents timeline names the start of a cut window @agents-timeline-window-cut", async ({ page }, testInfo) => {
  const errors = watchConsoleErrors(page);
  const ts = new Date(Date.now() - 3600_000).toISOString();
  // The page is cut and gives no seq to resume from.
  await mockJournalPages(page, () => ({
    truncated: true,
    events: [{ ts, kind: "run/start", run_id: "cut-1", agent: "coder", payload: { label: "Cut run" } }],
  }));
  await openAgentsTab(page);
  const notice = page.locator('[data-spec-id="WID-139"]');
  await expect(notice).toBeVisible({ timeout: 15_000 });
  await expect(notice).toContainText("starts from");
  // The notice names the start time of the shown data (the browser's own formatting).
  const startText = await page.evaluate((iso) => new Date(iso).toLocaleString(), ts);
  await expect(notice).toContainText(startText);
  await expect(page.locator('[role="alert"]:not(#__next-route-announcer__)')).toHaveCount(0);
  await testInfo.attach("cut window", { body: await page.screenshot(), contentType: "image/png" });
  expect(errors).toEqual([]);
});

/**
 * A window read over several pages is shown in full and carries no notice.
 *
 * @implements WID-138
 */
test("agents timeline reads every page and shows no notice @agents-timeline-window-full", async ({ page }, testInfo) => {
  const errors = watchConsoleErrors(page);
  const now = Date.now();
  const PAGE = 300;
  const TOTAL = 900;
  // 900 run/start events (seq 1..900), oldest first; seq 1 is the oldest run.
  await mockJournalPages(page, (minSeq) => {
    const first = Math.max(minSeq, 1);
    const events = Array.from({ length: Math.min(PAGE, TOTAL - first + 1) }, (_, i) => first + i).map((seq) => ({
      seq,
      ts: new Date(now - 20 * 3600_000 + seq * 60_000).toISOString(),
      kind: "run/start",
      run_id: `full-${seq}`,
      agent: "coder",
      payload: { label: seq === 1 ? "Oldest run" : `Run ${seq}` },
    }));
    return { truncated: first + PAGE <= TOTAL, events };
  });
  await openAgentsTab(page);
  await expect(page.locator('.timeline-capsule[aria-label="Oldest run"]').first()).toBeVisible({ timeout: 15_000 });
  await expect(page.locator('[data-spec-id="WID-139"]')).toHaveCount(0);
  await expect(page.locator('[role="alert"]:not(#__next-route-announcer__)')).toHaveCount(0);
  await testInfo.attach("full window", { body: await page.screenshot(), contentType: "image/png" });
  expect(errors).toEqual([]);
});

/**
 * Hovering and clicking capsules of different agents shows the same display
 * name for the same model in every popup and view.
 *
 * @implements WID-140
 */
test("every popup shows the same display name for a model @model-names", async ({ page }, testInfo) => {
  const { projectDir } = readPorts();
  const models = [
    { id: "model-names-alpha", model: "alpha-provider-id", display_name: "Registry Alpha" },
    { id: "model-names-beta", model: "beta-provider-id", display_name: "Registry Beta" },
  ].map((model) => ({
    ...model, provider: "fake", price: { input_per_m: 1, output_per_m: 2 },
    // FIE-035: a registry with no `vision: true` record is invalid and resolves no model.
    efforts: { high: 1 }, max_cost_usd: 1, vision: true,
  }));
  const runs = [
    { agent: "analyst", model: models[0].id, canonicalId: models[0].id, name: models[0].display_name },
    { agent: "coder", model: models[0].model, canonicalId: models[0].id, name: models[0].display_name },
    { agent: "tester", model: models[1].id, canonicalId: models[1].id, name: models[1].display_name },
    { agent: "analyst", model: `fake/${models[1].model}`, canonicalId: models[1].id, name: models[1].display_name },
    { agent: "coder", model: "unregistered-model", canonicalId: "unregistered-model", name: "unregistered-model" },
  ].map((run, i) => ({ ...run, id: `model-names-${i}`, label: `Model naming run ${i}` }));
  const registryPath = path.join(projectDir, "config", "llm.models.yaml");
  const originalRegistry = fs.existsSync(registryPath) ? fs.readFileSync(registryPath) : null;
  const observed: Array<{ run: string; model: string; view: string; name: string }> = [];
  try {
    fs.mkdirSync(path.dirname(registryPath), { recursive: true });
    // Persist an id whose registry entry is removed before the views open.
    const seedModels = [...models, {
      ...models[0], id: "unregistered-model", model: "removed-provider-id", display_name: "Removed model",
    }];
    fs.writeFileSync(registryPath, JSON.stringify({ version: 1, providers: ["fake"], models: seedModels }));
    execFileSync(pythonBin(), ["-c", `
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from src.journal.writer import JournalWriter
from src.tracing import bind_process_project

bind_process_project(sys.argv[1])
writer = JournalWriter(Path(sys.argv[1]))
for i, run in enumerate(json.loads(sys.argv[2])):
    start = datetime.now(UTC) - timedelta(minutes=15 + i * 2)
    for kind, offset, payload in [
        ("run/start", 0, {"label": run["label"], "model": run["model"]}),
        ("llm/call-finished", 30, {"model": run["model"], "cost_usd": 0.01}),
        ("run/end", 60, {"status": "ok"}),
    ]:
        writer.append(kind, payload, run_id=run["id"], agent=run["agent"],
                      ts=(start + timedelta(seconds=offset)).isoformat())
`, projectDir, JSON.stringify(runs)], { cwd: REPO_ROOT, timeout: 30_000 });
    fs.writeFileSync(registryPath, JSON.stringify({ version: 1, providers: ["fake"], models }));

    await page.setViewportSize({ width: 1440, height: 900 });
    await openAgentsTab(page);
    const modelLabel = uiLabel("timelineDetailModel");
    for (const run of runs) {
      const capsule = page.locator(`.timeline-capsule[aria-label^="${run.label}"]`);
      await expect(capsule).toHaveAttribute("aria-label", `${run.label} · ${run.name}`);
      await capsule.hover();
      const card = page.locator(".timeline-details-card[role=tooltip]");
      await expect(card.locator(".timeline-details-card-title")).toHaveText(run.label);
      await expect(card.locator(".timeline-details-card-row", {
        has: page.getByText(uiLabel("timelineDetailRole"), { exact: true }),
      }).locator(".timeline-details-card-value")).toHaveText(run.agent);
      const hoverModel = card.locator(".timeline-details-card-row", {
        has: page.getByText(modelLabel, { exact: true }),
      }).locator(".timeline-details-card-value");
      await expect(hoverModel).toHaveText(run.name);
      observed.push({ run: run.id, model: run.canonicalId, view: "hover", name: await hoverModel.innerText() });
      await step(page, null, `model-names hover ${run.id}`);

      await capsule.click();
      const panel = page.locator(".timeline-details-panel");
      const details = panel.locator(".timeline-run-details");
      await expect(details).toHaveAttribute("data-run-id", run.id);
      const factModel = details.locator('[data-section="facts"] .timeline-run-details-fact', {
        has: page.getByText(modelLabel, { exact: true }),
      }).locator("dd");
      const summaryModel = details.locator('[data-section="model"] div');
      for (const [view, value] of [["run facts", factModel], ["details", summaryModel]] as const) {
        await expect(value).toHaveText(run.name);
        observed.push({ run: run.id, model: run.canonicalId, view, name: await value.innerText() });
      }
      await expect(details.locator('[data-section="log"]')).toContainText(`llm/call-finished — ${run.name}`);
      await step(page, null, `model-names details ${run.id}`);
      await panel.getByRole("button", { name: "Close details panel" }).click();
      await expect(panel).toHaveCount(0);
    }
    for (const model of new Set(runs.map((run) => run.canonicalId))) {
      const names = observed.filter((item) => item.model === model).map((item) => item.name);
      expect([...new Set(names)], `display names for canonical model ${model}`).toHaveLength(1);
    }
  } finally {
    if (originalRegistry) fs.writeFileSync(registryPath, originalRegistry);
    else fs.unlinkSync(registryPath);
    await testInfo.attach("model-names", { body: JSON.stringify(observed, null, 2), contentType: "application/json" });
  }
});

/**
 * The hover card of a run capsule is a solid themed surface — opaque
 * background, border, rounded corners, padding and shadow — in both themes,
 * and the page raises no console error while it is shown.
 *
 * @implements WID-041
 */
for (const theme of ["light", "dark"] as const) {
  test(`run capsule hover card is a solid themed card in ${theme} @agents-timeline-hover-card-style`, async ({ page }, testInfo) => {
    const consoleErrors: string[] = [];
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.addInitScript((value) => localStorage.setItem("theme", value), theme);
    await openAgentsTab(page);
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);

    const capsule = page.locator('.timeline-capsule[aria-label="Triage checkout timeout"]').first();
    await expect(capsule).toBeVisible({ timeout: 15_000 });
    await capsule.hover();
    const card = page.locator(".timeline-details-card[role=tooltip]");
    await expect(card).toBeVisible();

    const style = await card.evaluate((el) => {
      const s = getComputedStyle(el);
      return {
        background: s.backgroundColor,
        borderTop: s.borderTopWidth,
        borderRight: s.borderRightWidth,
        borderBottom: s.borderBottomWidth,
        borderLeft: s.borderLeftWidth,
        radius: s.borderTopLeftRadius,
        paddingTop: s.paddingTop,
        paddingLeft: s.paddingLeft,
        shadow: s.boxShadow,
      };
    });
    await testInfo.attach(`hover-card-style-${theme}`, { body: JSON.stringify(style, null, 2), contentType: "application/json" });
    await testInfo.attach(`hover-card-${theme}`, { body: await page.screenshot(), contentType: "image/png" });
    await step(page, null, `Hover card in ${theme} theme`);

    const alpha = style.background.match(/^rgba\(.*,\s*([\d.]+)\)$/);
    expect(style.background).not.toBe("rgba(0, 0, 0, 0)");
    expect(style.background).not.toBe("transparent");
    if (alpha) expect(Number(alpha[1])).toBeGreaterThan(0);
    for (const width of [style.borderTop, style.borderRight, style.borderBottom, style.borderLeft]) {
      expect(parseFloat(width)).toBeGreaterThan(0);
    }
    expect(parseFloat(style.radius)).toBeGreaterThan(0);
    expect(parseFloat(style.paddingTop)).toBeGreaterThan(0);
    expect(parseFloat(style.paddingLeft)).toBeGreaterThan(0);
    expect(style.shadow).not.toBe("none");
    expect(consoleErrors, "console errors while the hover card is shown").toEqual([]);
  });
}

/**
 * Aborted runs end at run/aborted with outcome aborted and reason, runs with
 * task/done and no run/end end at task completion, and runs whose loop pid is
 * dead with no end event end at their last event with outcome lost — none drawn
 * as running to now, and aborted/lost outcomes are styled distinctly.
 *
 * @implements WID-037
 */
test("terminal outcomes: aborted, task-done and dead-loop lost runs end before now @agents-timeline-terminal-outcomes", async ({ page }, testInfo) => {
  const errors = watchConsoleErrors(page);
  const { projectDir } = readPorts();
  execFileSync(pythonBin(), ["-c", `
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from src.journal.writer import JournalWriter
from src.tracing import bind_process_project

bind_process_project(sys.argv[1])
writer = JournalWriter(Path(sys.argv[1]))
now = datetime.now(UTC)

# 1. Aborted run (loop_down): 21h ago -> 16h ago
writer.append(
    "run/start",
    {"label": "Deploy test", "task_id": "PLAN-COM-2782::deploy-test", "loop_pid": 2_000_000_001},
    run_id="e2e-terminal-aborted",
    agent="devops",
    ts=(now - timedelta(hours=21)).isoformat(),
)
writer.append(
    "run/aborted",
    {"task_id": "PLAN-COM-2782::deploy-test", "reason": "loop_down", "outcome": "failed", "loop_pid": 2_000_000_001},
    run_id="e2e-terminal-aborted",
    agent="devops",
    ts=(now - timedelta(hours=16)).isoformat(),
)

# 2. Task-done run without run/end: 14h ago -> 9h ago
writer.append(
    "run/start",
    {"label": "Task-done coder run", "task_id": "PLAN-COM-874::T1", "loop_pid": 2_000_000_002},
    run_id="e2e-terminal-task-done",
    agent="coding",
    ts=(now - timedelta(hours=14)).isoformat(),
)
writer.append(
    "task/done",
    {"task_id": "PLAN-COM-874::T1", "role": "coding", "status": "ok"},
    ts=(now - timedelta(hours=9)).isoformat(),
)

# 3. Dead-loop run without any end event: 7h ago -> last event 3h ago (lost)
writer.append(
    "run/start",
    {"label": "Dead-loop run", "loop_pid": 2_000_000_003},
    run_id="e2e-terminal-lost",
    agent="tester",
    ts=(now - timedelta(hours=7)).isoformat(),
)
writer.append(
    "llm/call-finished",
    {"cost_usd": 0.04},
    run_id="e2e-terminal-lost",
    agent="tester",
    ts=(now - timedelta(hours=3)).isoformat(),
)
`, projectDir], { cwd: REPO_ROOT, timeout: 30_000 });

  await page.setViewportSize({ width: 1440, height: 900 });
  await openAgentsTab(page, "24h");

  const abortedCapsule = page.locator('.timeline-capsule[aria-label="Deploy test · aborted (loop_down)"]');
  const taskDoneCapsule = page.locator('.timeline-capsule[aria-label="Task-done coder run"]');
  const lostCapsule = page.locator('.timeline-capsule[aria-label="Dead-loop run · lost"]');

  await expect(abortedCapsule).toBeVisible({ timeout: 15_000 });
  await expect(taskDoneCapsule).toBeVisible();
  await expect(lostCapsule).toBeVisible();

  await expect(abortedCapsule).toHaveAttribute("data-outcome", "aborted");
  await expect(taskDoneCapsule).toHaveAttribute("data-outcome", "success");
  await expect(lostCapsule).toHaveAttribute("data-outcome", "lost");

  const legend = page.getByTestId("legend-timeline");
  await expect(legend.locator('[data-legend-key="run:success"]')).toBeVisible();
  await expect(legend.locator('[data-legend-key="run:aborted"]')).toContainText("Agent run aborted");
  await expect(legend.locator('[data-legend-key="run:lost"]')).toContainText("Agent run lost");
  await expect(legend.locator('[data-legend-key="run:unknown"]')).toHaveCount(0);

  const lanesBox = (await page.locator(".timeline-lanes").boundingBox())!;
  const abortedBox = (await abortedCapsule.boundingBox())!;
  const taskDoneBox = (await taskDoneCapsule.boundingBox())!;
  const lostBox = (await lostCapsule.boundingBox())!;
  const lanesRight = lanesBox.x + lanesBox.width;

  // Each run terminates at its event time hours before now, not stretched to the right edge.
  expect(abortedBox.x + abortedBox.width).toBeLessThan(lanesBox.x + lanesBox.width * 0.45);
  expect(taskDoneBox.x + taskDoneBox.width).toBeLessThan(lanesBox.x + lanesBox.width * 0.72);
  expect(lostBox.x + lostBox.width).toBeLessThan(lanesRight - 80);

  const bgColors = await Promise.all([
    abortedCapsule.evaluate((el) => getComputedStyle(el).backgroundColor),
    taskDoneCapsule.evaluate((el) => getComputedStyle(el).backgroundColor),
    lostCapsule.evaluate((el) => getComputedStyle(el).backgroundColor),
  ]);
  expect(new Set(bgColors).size).toBe(3);

  const outcomeLabel = uiLabel("timelineDetailOutcome");
  await abortedCapsule.hover();
  const card = page.locator(".timeline-details-card[role=tooltip]");
  await expect(card.locator(".timeline-details-card-row", {
    has: page.locator(".timeline-details-card-label", { hasText: outcomeLabel }),
  }).locator(".timeline-details-card-value")).toHaveText("aborted (loop_down)");

  await lostCapsule.hover();
  await expect(card.locator(".timeline-details-card-row", {
    has: page.locator(".timeline-details-card-label", { hasText: outcomeLabel }),
  }).locator(".timeline-details-card-value")).toHaveText("lost");

  await page.mouse.move(5, 5);
  await expect(card).toHaveCount(0);

  await testInfo.attach("agents-timeline-terminal-outcomes", { body: await page.screenshot(), contentType: "image/png" });
  await step(page, null, "Agents timeline terminal outcomes");
  expect(errors, "console and runtime errors").toEqual([]);
});
