import { spawnSync } from "node:child_process";
import path from "node:path";
import { expect, type Page } from "@playwright/test";
import { pythonBin, REPO_ROOT } from "../stand.js";
import { test } from "./console-guard.js";
import { openView, openWorkspace, openElementViewByUrl, readPorts, mcpHeaders, mcpCallTool } from "./helpers.js";

/** @implements REQ-190 — actual screens, with fault injection at the MCP boundary. */
const running = { engine_running: true, roles: { coder: "working" }, paused_roles: {}, roles_without_account: [], pool_parked: false, stand_stale: false };
const host = (id: string) => ({ id, title: id, element_type: "host", aspect: "implementation", status: "reviewed", parent: null, children: [], relationships: {} });

async function answers(page: Page, data: Record<string, unknown>, errors: Record<string, string> = {}) {
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    const name = body?.params?.name;
    if (!(name in data) && !(name in errors)) return route.continue();
    await route.fulfill({ json: { jsonrpc: "2.0", id: body.id, result: {
      ...(name in errors ? { isError: true } : {}),
      content: [{ type: "text", text: name in errors ? errors[name] : JSON.stringify(data[name]) }],
    } } });
  });
}

async function screenshot(page: Page, name: string) {
  const path = test.info().outputPath(`${name}.png`);
  await page.screenshot({ path });
  await test.info().attach(name, { path, contentType: "image/png" });
}

for (const [state, status, reason] of [
  ["normal", running, "engine is running"],
  ["normal", { ...running, roles: { coder: "stopped" } }, "agents are idle"],
  ["stopped", { ...running, engine_running: false }, "no fresh engine heartbeat"],
  ["stopped", { ...running, engine_running: false, execution_loop_down: { reason: "watchdog stopped the loop", ts: "2026-10-20T18:00:00Z" } }, "watchdog stopped the loop"],
  ["paused", { ...running, roles: { coder: "stopped" }, paused_roles: { coder: "the agent pause toggle is on since 2026-10-20T18:00:00Z" } }, "pause toggle is on"],
] as const) {
  test(`honest UI: ${state}, ${reason} @honest-ui @req190-states`, async ({ page }) => {
    await answers(page, { pipeline_status: status });
    await openView(page, "inbox");
    const chip = page.getByTestId("pipeline-indicator");
    await expect(chip).toHaveAttribute("data-state", state);
    await expect(chip).toHaveText(`Pipeline ${state === "normal" ? "running" : state}`);
    if (state === "normal") {
      // Resolve the theme's stopped color through CSS, then compare the actual chip.
      const stoppedColor = await chip.evaluate((node) => {
        const sample = document.createElement("span");
        sample.style.color = "var(--pipeline-stopped)";
        node.appendChild(sample);
        const color = getComputedStyle(sample).color;
        sample.remove();
        return color;
      });
      await expect(chip).not.toHaveCSS("color", stoppedColor);
    }
    await expect(chip).toHaveAttribute("title", new RegExp(reason));
    await chip.hover();
    await expect(page.getByRole("tooltip")).toContainText(reason);
    if (state !== "normal") {
      const before = page.url();
      await chip.click();
      await expect(page.getByTestId("pipeline-reason")).toContainText(reason);
      if ("execution_loop_down" in status) {
        await expect(page.getByTestId("pipeline-reason")).toContainText("since 2026-10-20T18:00:00Z");
      }
      await expect(page).toHaveURL(before);
      await expect(page.getByTestId("pipeline-reason").getByRole("link")).toHaveAttribute("href", /view=timeline/);
      await screenshot(page, `pipeline-${state}-reason`);
      await page.keyboard.press("Escape");
      await expect(page.getByTestId("pipeline-reason")).toHaveCount(0);
      await chip.click();
      await page.getByTestId("pipeline-reason").getByRole("link").click();
      await expect(page.getByTestId("agents-pipeline-state")).toContainText(reason);
    } else {
      await screenshot(page, reason.includes("idle") ? "pipeline-idle" : "pipeline-running");
    }
  });
}

const ERROR_TOAST = '[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]';

/** @implements REQ-190 — AC-4: the toolbar chip on the main page says running, paused or stopped and why. */
for (const [label, status, reason] of [
  ["running", running, "engine is running"],
  ["paused", { ...running, roles: { coder: "stopped" }, paused_roles: { coder: "the agent pause toggle is on" } }, "coder: the agent pause toggle is on"],
  ["stopped", { ...running, engine_running: false, execution_loop_down: { reason: "watchdog stopped the loop", ts: "2026-10-20T18:00:00Z" } }, "watchdog stopped the loop since 2026-10-20T18:00:00Z"],
] as const) {
  test(`honest UI: main page chip says ${label} with its reason @honest-ui @req190-chip`, async ({ page }) => {
    const errors: string[] = [];
    page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
    await answers(page, { pipeline_status: status });
    const ports = readPorts();
    await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${ports.mcpPort};`);
    await page.goto(ports.baseUrl, { waitUntil: "load" });
    // Plugin header actions land beside the chip once plugins are ready; hovering earlier can end on a shifted neighbour.
    await page.waitForFunction(
      () => (window as unknown as { __specEditor?: { plugins?: { status?: string } } }).__specEditor?.plugins?.status === "ready",
    );
    const chip = page.getByTestId("pipeline-indicator");
    await expect(chip).toHaveText(`Pipeline ${label}`);
    const red = await chip.evaluate((node) => {
      const sample = document.createElement("span");
      sample.style.color = "var(--pipeline-stopped)";
      node.appendChild(sample);
      const color = getComputedStyle(sample).color;
      sample.remove();
      return color;
    });
    if (label === "stopped") await expect(chip).toHaveCSS("color", red);
    else await expect(chip).not.toHaveCSS("color", red);
    await expect(async () => {
      await chip.hover();
      await expect(page.getByRole("tooltip")).toContainText(reason, { timeout: 2500 });
    }).toPass();
    await screenshot(page, `chip-${label}`);
    if (label === "stopped") {
      await chip.click();
      await expect(page.getByTestId("pipeline-reason")).toContainText(reason);
      await screenshot(page, "chip-stopped-reason");
    }
    await expect(page.locator(ERROR_TOAST)).toHaveCount(0);
    expect(errors).toEqual([]);
  });
}

test("honest UI: Inbox names the read failures and fixes @honest-ui @req190-states", async ({ page }) => {
  await answers(page, { pipeline_status: running }, { source_cost_get: "Cost index cannot be opened: permission denied", pool_records_get: "Account pool cannot be opened: disk read failed" });
  await openView(page, "inbox");
  await page.getByText("System status and usage", { exact: true }).click();
  await expect(page.getByTestId("source-cost-error")).toContainText("permission denied");
  await expect(page.getByTestId("pool-table-error")).toContainText("disk read failed");
  for (const id of ["source-cost-error", "pool-table-error"]) {
    await expect(page.getByTestId(id)).toContainText("reload the page");
    await expect(page.getByTestId(id)).not.toContainText("Data unavailable");
  }
  await screenshot(page, "inbox-read-reasons");
});

for (const healthFails of [true, false]) {
  test(`honest UI: Agents explains ${healthFails ? "failed" : "missing"} memory backend @honest-ui @req190-states`, async ({ page }) => {
    await answers(page, {
      pipeline_status: running,
      ...(healthFails ? {} : { registry_get: { agents: [] } }),
    }, { ...(healthFails ? { registry_get: "Health snapshot cannot be read: access denied" } : {}), pool_records_get: "Pool storage is unreadable", projection_get: "Stand projection is unreadable" });
    const ports = readPorts();
    await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${ports.mcpPort};`);
    await page.goto(`${ports.baseUrl}?time=design&media=dynamic&view=timeline`);
    const memory = page.getByTestId("pipeline-memory-backend");
    await expect(memory).toContainText(healthFails ? "access denied" : "did not report a memory backend");
    await expect(memory).toContainText("reload the page");
    await page.getByRole("button", { name: "Show pool & stand" }).click();
    await expect(page.getByTestId("pipeline-pool-error")).toContainText("Pool storage is unreadable");
    await expect(page.getByTestId("pipeline-stand-error")).toContainText("Stand projection is unreadable");
    await expect(page.getByTestId("pipeline-skeleton")).toHaveCount(0);
    await screenshot(page, `agents-memory-${healthFails ? "failed" : "missing"}`);
  });
}

test("honest UI: Workspace picks a usable host and only writes an explicit selection @honest-ui @req190-states", async ({ page }) => {
  await answers(page, {
    pipeline_status: running,
    list_all_elements: { elements: [host("HOST-empty"), host("HOST-live")] },
    element_attributes: { attributes: { "HOST-empty": {}, "HOST-live": { base_url: "https://stand.example/" } } },
  });
  await page.route("https://stand.example/**", (route) => route.fulfill({ contentType: "text/html", body: "<h1>Usable stand</h1>" }));
  await openWorkspace(page, "stand");
  await expect(page.getByTestId("stand-panel-iframe")).toHaveAttribute("src", "https://stand.example/");
  // The axis params (`time`/`media`/`window`, COM-510) are the app's own address; a default host is never written.
  await expect(page).toHaveURL(/[?&]view=workspace&tab=stand(&|$)/);
  expect(new URL(page.url()).searchParams.has("host")).toBe(false);
  await screenshot(page, "workspace-usable-default");
  await page.locator("#stand-panel-env-picker").selectOption("HOST-empty");
  await expect(page).toHaveURL(/host=HOST-empty/);
  await expect(page.getByTestId("stand-panel-missing-url")).toContainText("Set base_url on HOST-empty");
  await page.reload();
  await expect(page.getByTestId("stand-panel-missing-url")).toContainText("HOST-empty");
  await expect(page).toHaveURL(/host=HOST-empty/);
});

for (const hungRead of ["list_all_elements", "element_attributes"] as const) {
  test(`honest UI: ${hungRead} times out within 3.5 s and Retry recovers @honest-ui @req190-states`, async ({ page }) => {
    let hang = true;
    // Measure rendered loading → rendered error, including both MCP reads.
    await page.addInitScript(() => {
      const timing = { started: 0, elapsed: 0 };
      Object.assign(window, { __environmentLoadTiming: timing });
      new MutationObserver(() => {
        if (!timing.started && document.querySelector('[data-testid="workspace-panel-stand"]')) timing.started = performance.now();
        if (timing.started && !timing.elapsed && document.querySelector('[data-testid="stand-panel-missing-env"]')) timing.elapsed = performance.now() - timing.started;
      }).observe(document, { childList: true, subtree: true });
    });
    await answers(page, { pipeline_status: running, list_all_elements: { elements: [host("HOST-live")] }, element_attributes: { attributes: { "HOST-live": { base_url: "https://stand.example/" } } } });
    await page.route("https://stand.example/**", (route) => route.fulfill({ contentType: "text/html", body: "<h1>Stand</h1>" }));
    await page.route("**/mcp", async (route) => {
      const name = route.request().postDataJSON()?.params?.name;
      if (hang && name === hungRead) return; // Never answers.
      // The attributes case must share its deadline with a slow list read.
      if (hang && hungRead === "element_attributes" && name === "list_all_elements") await new Promise((resolve) => setTimeout(resolve, 1000));
      await route.fallback();
    });
    await openWorkspace(page, "stand");
    const panel = page.getByTestId("workspace-panel-stand");
    await expect(panel).toContainText(/did not answer within 3.2 s/, { timeout: 3500 });
    await expect(panel).toContainText("Check that the MCP server is running, then retry");
    const elapsed = await page.evaluate(() => (window as unknown as { __environmentLoadTiming: { elapsed: number } }).__environmentLoadTiming.elapsed);
    expect(elapsed).toBeGreaterThan(0);
    expect(elapsed).toBeLessThanOrEqual(3500);
    await screenshot(page, `workspace-${hungRead}-timeout`);
    hang = false;
    await page.getByTestId("stand-panel-retry").click();
    await expect(page.getByTestId("stand-panel-iframe")).toHaveAttribute("src", "https://stand.example/");
  });
}

test("honest UI: fixture status is shown without mocking the MCP answer @honest-ui @req190-states", async ({ page }) => {
  await openView(page, "inbox");
  const ports = readPorts();
  const response = await page.request.post(`http://127.0.0.1:${ports.mcpPort}/mcp`, { headers: mcpHeaders(), data: {
    jsonrpc: "2.0", id: 190, method: "tools/call", params: { name: "pipeline_status", arguments: { project_path: ports.projectDir } },
  } });
  expect(response.ok()).toBeTruthy();
  const envelope = await response.json();
  expect(envelope.result.isError).not.toBe(true);
  const status = JSON.parse(envelope.result.content[0].text);
  const chip = page.getByTestId("pipeline-indicator");
  await expect(chip).toHaveAttribute("data-state", status.engine_running ? /normal|attention|paused/ : "stopped");
  await expect(chip).toHaveAttribute("title", /\S+/);
  await screenshot(page, "fixture-status-real-answer");
});

/** @implements REQ-190 — AC-6: the chip follows the current engine run, not sweeps of an earlier one. */
test("honest UI: chip shows the current engine run since its restart @honest-ui @req190-liveness", async ({ page, stand }) => {
  const errors: string[] = [];
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  const minutesAgo = (m: number) => new Date(Date.now() - m * 60_000).toISOString().replace(/\.\d+Z$/, "Z");
  const earlier = [40, 41, 42].map((cycle, i) => ({ cycle, ts: minutesAgo(30 - i) }));
  const current = [1, 2].map((cycle, i) => ({ cycle, ts: minutesAgo(1 - i) }));
  // Restart the engine fixture: heartbeats of an earlier run, then cycle 1 of the current one.
  const seeded = spawnSync(pythonBin(), ["-c", `
import json, sys
from pathlib import Path
from src.tracing import bind_process_project, drain_op_events, emit_op_event
project = Path(sys.argv[1])
bind_process_project(project)
for beat in json.loads(sys.argv[2]):
    emit_op_event("engine/heartbeat", "info", "engine/heartbeat", {"cycle": beat["cycle"], "plans_checked": 7},
                  project_path=project, ts=beat["ts"], element_id="COM-696", element_in_model=True,
                  delivery=True, operation="engine/heartbeat")
drain_op_events()
`, stand.projectDir, JSON.stringify([...earlier, ...current])], {
    cwd: REPO_ROOT, encoding: "utf8", timeout: 15_000,
    env: { ...process.env, SPEC_EDITOR_PROJECT: stand.projectDir, SPEC_EDITOR_HOME: path.join(stand.runDir, "home"), PYTHONDONTWRITEBYTECODE: "1" },
  });
  expect(seeded.status, seeded.error?.message ?? seeded.stderr).toBe(0);
  // The seeding process is not the store owner: its beats reach events.db when the server drains its spill (COM-1148).
  await expect.poll(
    async () => JSON.parse(await mcpCallTool(stand.mcpPort, "pipeline_status", { project_path: stand.projectDir })),
    { timeout: 10_000 },
  ).toMatchObject({ engine_running: true, engine_since: current[0].ts, engine_last_heartbeat: current[1].ts });

  await answers(page, {
    list_all_elements: { elements: [host("HOST-empty"), host("HOST-live")] },
    element_attributes: { attributes: { "HOST-empty": {}, "HOST-live": { base_url: "https://stand.example/" } } },
  });
  await page.route("https://stand.example/**", (route) => route.fulfill({ contentType: "text/html", body: "<h1>Usable stand</h1>" }));
  await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${stand.mcpPort};`);
  await page.goto(stand.baseUrl, { waitUntil: "load" });
  await page.waitForFunction(
    () => (window as unknown as { __specEditor?: { plugins?: { status?: string } } }).__specEditor?.plugins?.status === "ready",
  );
  const chip = page.getByTestId("pipeline-indicator");
  await expect(chip).not.toHaveAttribute("data-state", /stopped|nodata|pending/);
  await expect(chip).toHaveAttribute("title", new RegExp(`since ${current[0].ts}`));
  await expect(async () => {
    await chip.hover();
    await expect(page.getByRole("tooltip")).toContainText(`Engine running since ${current[0].ts}, last heartbeat ${current[1].ts}`, { timeout: 2500 });
  }).toPass();
  const tip = await page.getByRole("tooltip").innerText();
  for (const past of earlier) expect(tip).not.toContain(past.ts);
  expect(tip).not.toMatch(/sweeps?|cycles?|\b42\b/i);
  await screenshot(page, "chip-current-run-liveness");

  await openWorkspace(page, "stand");
  await expect(page.getByTestId("stand-panel-iframe")).toHaveAttribute("src", "https://stand.example/");
  expect(new URL(page.url()).searchParams.has("host")).toBe(false);
  await screenshot(page, "workspace-default-with-base-url");
  await expect(page.locator(ERROR_TOAST)).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("honest UI: Run Text names the unreadable event log and the fix @honest-ui @req190-states", async ({ page }) => {
  await answers(page, { pipeline_status: running, get_trace: { level: "warn", origin: "own" } }, { query_runtime: "Event store cannot be opened: permission denied" });
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "run", media: "text", viewTestId: "run-text-log" });
  const error = page.getByTestId("run-text-log-error");
  await expect(error).toContainText("permission denied");
  await expect(error).toContainText("reload the page");
  await expect(error).not.toContainText("Data unavailable");
  await expect(page.getByTestId("run-text-log-empty")).toHaveCount(0);
  await screenshot(page, "run-text-read-reason");
});
