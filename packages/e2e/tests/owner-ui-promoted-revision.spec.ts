import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { expect, type APIRequestContext } from "@playwright/test";
import { FIXTURE_PROJECT_KEY } from "../fixture-project.js";
import { currentStand, pythonBin, REPO_ROOT, standPluginsPath } from "../stand.js";
import { test } from "./console-guard.js";
import { mcpCallTool, readPorts } from "./helpers.js";

/**
 * The owner's UI shows the revision the server reports as promoted, with no
 * console errors and no error toasts. Off CI that is the live 3080 process.
 * A CI runner (HOST-sn1, SRC-BUG-1567) has no owner installation on 3080:
 * there this worker's stand is the owner UI, and the spec journals the
 * promotion of the revision the stand's frontend build is served from (no MCP
 * tool promotes) before reading it back through agent_health.
 *
 * @implements REQ-218
 * @implements REQ-219
 */
const LIVE_UI = "http://127.0.0.1:3080/";
const LIVE = !process.env.CI;

// The live installation uses the fixture's project key too.
if (LIVE) test.use({ extraHTTPHeaders: { "X-Project-Key": FIXTURE_PROJECT_KEY } });

async function livePromotedRevision(request: APIRequestContext): Promise<string> {
  const res = await request.post(`${LIVE_UI}api/mcp`, {
    data: { jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "agent_health", arguments: {} } },
  });
  expect(res.ok()).toBe(true);
  const body = (await res.json()) as { result?: { content?: Array<{ text?: string }> } };
  const health = JSON.parse(body.result?.content?.[0]?.text ?? "{}") as { blue_revision?: { revision?: string | null } };
  return health.blue_revision?.revision ?? "";
}

/** The build id of the frontend the stand's `next start` serves (next.config.js: generateBuildId). */
function servedBuildRevision(): string {
  const buildId = path.join(REPO_ROOT, "packages", "frontend", process.env.SPEC_NEXT_DIST_DIR || ".next", "BUILD_ID");
  return fs.readFileSync(buildId, "utf8").trim();
}

/** Journals the promotion of `revision` into the stand project, as the blue/green promotion does. */
function journalPromotion(projectDir: string, revision: string): void {
  const result = spawnSync(
    pythonBin(),
    [
      "-c",
      `
import sys
from datetime import UTC, datetime
from src.journal.writer import JournalWriter
from src.tracing import bind_process_project
bind_process_project(sys.argv[1])
JournalWriter(sys.argv[1]).append(
    "delivery/blue-revision-promoted",
    {"revision": sys.argv[2], "to_revision": sys.argv[2], "at": datetime.now(UTC).isoformat()},
)
`,
      projectDir,
      revision,
    ],
    {
      cwd: REPO_ROOT,
      encoding: "utf8",
      timeout: 15_000,
      env: {
        ...process.env,
        SPEC_EDITOR_PROJECT: projectDir,
        SPEC_EDITOR_HOME: path.join(currentStand().runDir, "home"),
        SPEC_EDITOR_PLUGINS_PATH: standPluginsPath(currentStand().runDir),
        PYTHONDONTWRITEBYTECODE: "1",
      },
    },
  );
  expect(result.status, result.error?.message ?? result.stderr).toBe(0);
}

async function standPromotedRevision(): Promise<string> {
  const { mcpPort, projectDir } = readPorts();
  const served = servedBuildRevision();
  journalPromotion(projectDir, served);
  // The journalling process is not the store owner: the promotion reaches events.db when the server drains its spill (COM-1148).
  let revision = "";
  await expect
    .poll(
      async () => {
        const health = JSON.parse(await mcpCallTool(mcpPort, "agent_health", {})) as { blue_revision?: { revision?: string | null } };
        revision = health.blue_revision?.revision ?? "";
        return revision;
      },
      { message: "agent_health reports the journalled promotion", timeout: 15_000 },
    )
    .toBe(served);
  return revision;
}

test("owner UI build revision equals the promoted revision @served-frontend-revision", async ({ page, request }, testInfo) => {
  test.setTimeout(120_000);
  const consoleErrors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("pageerror", (err) => consoleErrors.push(`uncaught: ${err.message}`));

  const promoted = LIVE ? await livePromotedRevision(request) : await standPromotedRevision();
  // The stand's frontend reaches its MCP server by the port openView (helpers.ts) hands it too.
  if (!LIVE) await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${readPorts().mcpPort};`);
  await page.goto(LIVE ? LIVE_UI : readPorts().baseUrl);
  // SRC-BUG-978: the revision has no line of its own; it is the first line of the theme button hint
  // («Snapshot <id> · Built <time>\nCommit <sha>»).
  const themeButton = page.getByTestId("theme-switch");
  await expect(themeButton).toBeVisible();
  const tip = (await themeButton.getAttribute("data-tip")) ?? "";
  const shown = /^Snapshot (\S+)/.exec(tip)?.[1] ?? "";
  expect(promoted, "server reports a promoted revision").not.toBe("");
  expect(shown).toBe(promoted);

  await expect(page.locator('[role="alert"], [data-testid*="toast" i]').filter({ hasText: /error|failed/i })).toHaveCount(0);
  expect(consoleErrors, "console errors on the owner UI").toEqual([]);

  const shot = testInfo.outputPath("owner-ui-promoted-revision.png");
  await page.screenshot({ path: shot });
  await testInfo.attach("owner-ui-promoted-revision", { path: shot, contentType: "image/png" });
});
