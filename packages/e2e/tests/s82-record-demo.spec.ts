import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, readPorts, step } from "./helpers.js";

/**
 * «Record demo» on a detailed scenario (WID-119): a scenario of the bookstore
 * example (`data/examples/bookstore`, SCN-001 "Customer browses and searches
 * books") detailed into three steps, recorded on the local stand. Two steps
 * carry their UI action already; the third has none, so the card asks for it
 * once before recording. The card then shows the poster, the player and one
 * chapter per step. Without a writable media directory the recording ends at
 * once with an error naming it (SRC-BUG-1146).
 *
 * @implements WID-119
 * @implements CON-163 -- the demo's operation events land on the stand's server
 * and project (SCN-001-D1 is found); a refused write names both.
 */
const PARENT = "SCN-001";
const SCENARIO = "SCN-001-D1";
const HOST = "HOST-local";
const STEPS: Array<[string, string, string | null]> = [
  ["STP-801", "Customer visits the bookstore", "goto /"],
  ["STP-802", "Browses categories", "goto /?view=workspace"],
  ["STP-803", "Views book details", null],
];
const MISSING_ACTION = "goto /?element=MOD-1&time=design&media=text";

async function write(mcpPort: number, args: Record<string, unknown>): Promise<void> {
  const text = await mcpCallTool(mcpPort, "write_element", args);
  if (/"status":\s*"error"/.test(text)) throw new Error(`seed ${String(args.id)} refused: ${text}`);
}

test.beforeAll(async () => {
  const { mcpPort, baseUrl } = readPorts();
  await write(mcpPort, {
    intent: "create",
    id: HOST,
    aspect: "implementation",
    element_type: "host",
    title: "Local stand",
    status: "confirmed",
    derived_from: [],
    attributes: { kind: "dev", base_url: baseUrl, mcp_url: `http://127.0.0.1:${mcpPort}/mcp` },
  });
  await write(mcpPort, {
    intent: "create",
    id: PARENT,
    aspect: "user_scenarios",
    element_type: "high_level_scenario",
    title: "Customer browses and searches books",
    status: "confirmed",
    derived_from: [],
  });
  await write(mcpPort, {
    intent: "create",
    id: SCENARIO,
    aspect: "user_scenarios",
    element_type: "detailed_scenario",
    title: "Customer finds a book and opens its details",
    status: "confirmed",
    parent: PARENT,
    derived_from: [],
    content: "Bookstore example SCN-001: the customer visits the store, browses categories and views a book.",
  });
  for (const [id, title, action] of STEPS) {
    await write(mcpPort, {
      intent: "create",
      id,
      aspect: "user_scenarios",
      element_type: "step",
      title,
      status: "confirmed",
      parent: SCENARIO,
      derived_from: [],
      attributes: { read_only: true, ...(action ? { ui_action: action } : {}) },
    });
  }
  for (let i = 0; i < STEPS.length - 1; i++) {
    await mcpCallTool(mcpPort, "add_relationship", { source_id: STEPS[i][0], rel_type: "next_step", target_id: STEPS[i + 1][0] });
  }
});

test.afterAll(async () => {
  const { mcpPort } = readPorts();
  for (const id of [...STEPS.map(([s]) => s), SCENARIO, PARENT, HOST]) {
    await mcpCallTool(mcpPort, "delete_element", { element_id: id, force: true }).catch(() => undefined);
  }
});

test("«Record demo» records the bookstore scenario on the local stand @record-demo @mcp-write-delete", async ({ page }) => {
  test.setTimeout(240_000);
  await page.setViewportSize({ width: 1440, height: 1000 });
  await openElementViewByUrl(page, { elementId: SCENARIO, time: "design", media: "text", viewTestId: "element-design-text" });
  const panel = page.locator('[data-spec-id="WID-119"]');
  await expect(panel).toBeVisible();
  await expect(panel.locator('[data-testid="demo-record-host"]')).toHaveValue(HOST);
  await panel.locator('[data-testid="demo-record-lang"]').fill("en");

  // STP-803 has no UI action: the card asks for it instead of recording.
  await panel.locator('[data-testid="demo-record-btn"]').click();
  const missing = panel.locator('[data-testid="demo-record-action-STP-803"]');
  await expect(missing).toBeVisible({ timeout: 30_000 });
  await expect(panel.locator('[data-testid^="demo-record-action-"]')).toHaveCount(1);
  await missing.fill(MISSING_ACTION);
  await panel.locator('[data-testid="demo-record-btn"]').click();

  // A failed recording ends with its error: fail on it rather than wait out the chapters.
  const chapters = panel.locator('[data-testid="demo-record-chapters"] li');
  const failure = panel.getByRole("alert");
  await expect(chapters.or(failure).first()).toBeVisible({ timeout: 180_000 });
  expect(await failure.count(), (await failure.allTextContents()).join("\n")).toBe(0);
  await expect(chapters).toHaveCount(STEPS.length);
  for (const [i, [, title]] of STEPS.entries()) await expect(chapters.nth(i)).toContainText(title);
  await expect(chapters.first()).toContainText("0:00");
  await expect(panel.locator('[data-testid="demo-record-missing"]')).toHaveCount(0);

  const poster = panel.locator('[data-testid="demo-record-poster"]');
  await expect(poster).toBeVisible();
  await expect.poll(() => poster.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBeGreaterThan(0);
  const video = panel.locator('[data-testid="demo-record-video"]');
  await expect(video).toBeVisible();
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.readyState)).toBeGreaterThan(0);

  // The answer was stored on the step: a second recording asks nothing.
  const stored = JSON.parse(await mcpCallTool(readPorts().mcpPort, "read_element", { element_id: "STP-803" }));
  expect(stored.attributes.ui_action).toBe(MISSING_ACTION);

  // @implements CON-163 -- read the results through the MCP server/project
  // that seeded the scenario, including when the default trace level is warn.
  const runId = JSON.parse(await mcpCallTool(readPorts().mcpPort, "read_element", { element_id: SCENARIO })).attributes.media.run_id;
  let events: Array<{ event: string; host: string; element_id: string; payload: { step?: string } }> = [];
  await expect.poll(async () => {
    events = JSON.parse(await mcpCallTool(readPorts().mcpPort, "query_runtime", { element: SCENARIO, run_id: runId })).events;
    return events.length;
  }).toBe(STEPS.length + 1);
  expect(events.every((e) => e.host === HOST && e.element_id === SCENARIO)).toBe(true);
  expect(events.filter((e) => e.event === "demo/step").map((e) => e.payload.step)).toEqual(STEPS.map(([id]) => id));
  expect(events.filter((e) => e.event === "demo/run")).toHaveLength(1);

  await panel.scrollIntoViewIfNeeded();
  await step(page, null, "record-demo-scenario-card");
});

test("«Record demo» without a writable media directory ends with an error naming it @record-demo-missing-piece @mcp-write-delete", async ({ page }) => {
  test.setTimeout(90_000);
  // A plain file where the media directory goes: no recording can be written,
  // whoever the server runs as.
  const media = path.join(readPorts().projectDir, "media");
  const aside = `${media}.e2e-aside`;
  const hadMedia = fs.existsSync(media);
  if (hadMedia) fs.renameSync(media, aside);
  fs.writeFileSync(media, "");
  try {
    await openElementViewByUrl(page, { elementId: SCENARIO, time: "design", media: "text", viewTestId: "element-design-text" });
    const panel = page.locator('[data-spec-id="WID-119"]');
    await expect(panel).toBeVisible();
    await panel.locator('[data-testid="demo-record-lang"]').fill("en");
    const button = panel.locator('[data-testid="demo-record-btn"]');
    await button.click();
    const failure = panel.getByRole("alert");
    const ask = panel.locator('[data-testid="demo-record-action-STP-803"]');
    await expect(failure.or(ask)).toBeVisible({ timeout: 30_000 });
    if (await ask.isVisible()) {
      await ask.fill(MISSING_ACTION);
      await button.click();
    }
    await expect(failure).toContainText("demo record needs write permission", { timeout: 30_000 });
    await expect(failure).toContainText(path.join("media", ".tmp"));
    await expect(button).toHaveText("Record demo");
    await step(page, null, "record-demo-missing-piece");
  } finally {
    fs.rmSync(media, { force: true });
    if (hadMedia) fs.renameSync(aside, media);
  }
});

test("«Record demo» names the selected server and project when its event write is refused @record-demo @mcp-write-delete", async ({ page }) => {
  // @implements CON-163 -- a distinct stand endpoint must receive the write;
  // refusing it must surface its address and the seeded project's identity.
  const { mcpPort, baseUrl, projectDir } = readPorts();
  const requests: Array<{ headers: http.IncomingHttpHeaders; body: any }> = [];
  const server = http.createServer((req, res) => {
    let body = "";
    req.on("data", (chunk) => { body += chunk; });
    req.on("end", () => {
      requests.push({ headers: req.headers, body: JSON.parse(body) });
      res.writeHead(403, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ error: "project_mismatch" }));
    });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address() as { port: number };
  const mcpUrl = `http://127.0.0.1:${address.port}/mcp`;
  const host = "HOST-demo-refused";
  try {
    await write(mcpPort, {
      intent: "create", id: host, aspect: "implementation", element_type: "host",
      title: "Refused event stand", status: "confirmed", derived_from: [],
      attributes: { kind: "dev", base_url: baseUrl, mcp_url: mcpUrl },
    });
    await openElementViewByUrl(page, { elementId: SCENARIO, time: "design", media: "text", viewTestId: "element-design-text" });
    const panel = page.locator('[data-spec-id="WID-119"]');
    await panel.locator('[data-testid="demo-record-host"]').selectOption(host);
    const button = panel.locator('[data-testid="demo-record-btn"]');
    await button.click();
    const failure = panel.getByRole("alert");
    const ask = panel.locator('[data-testid="demo-record-action-STP-803"]');
    await expect(failure.or(ask)).toBeVisible({ timeout: 30_000 });
    if (await ask.isVisible()) {
      await ask.fill(MISSING_ACTION);
      await button.click();
    }
    await expect(failure).toContainText("event write refused", { timeout: 30_000 });
    await expect(failure).toContainText(mcpUrl);
    await expect(failure).toContainText("project se");
    await expect(failure).toContainText(projectDir);
    expect(requests).toHaveLength(1);
    expect(requests[0].headers["x-project-key"]).toBe("se");
    expect(requests[0].headers["x-project-path"]).toBeUndefined();
    expect(requests[0].body.params.name).toBe("demo_record_event");
    expect(requests[0].body.params.arguments).toMatchObject({
      project_key: "se", element_id: SCENARIO, host,
    });
    expect(requests[0].body.params.arguments.project_path).toBeUndefined();
  } finally {
    await mcpCallTool(mcpPort, "delete_element", { element_id: host, force: true });
    await new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
  }
});
