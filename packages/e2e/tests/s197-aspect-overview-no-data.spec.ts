import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { expect, type Page } from "@playwright/test";
import { currentStand, pythonBin, REPO_ROOT, standPluginsPath } from "../stand.js";
import { test } from "./console-guard.js";
import { mcpCallTool, openView, readPorts } from "./helpers.js";

/**
 * S197 — the aspect overview's code and test figures at 1440x900 come from
 * `@implements` markers and passed acceptance criteria, and an aspect with
 * neither reads "no data" and is not coloured hole; the trace map (`?view=trace`,
 * SCR-009) shows the same figures.
 *
 * The stand gets two seeds of its own: a data entity with an `@implements`
 * marker in the fixture's `.code-repo` and a `task/verify` record that passed
 * its one criterion (the only data entity, so its aspect is all data), and a
 * non-functional requirement with no marker and no criterion — a requirement
 * leaf without code or test, which would otherwise be a hole.
 *
 * @implements WID-086
 * @implements WID-128
 */
const ROOT = '[data-spec-id="WID-081"]';
const DATA_ID = "AOND-ENT-1";
const DATA_ASPECT = "data_entities";
const EMPTY_ID = "AOND-NFR-1";
const EMPTY_ASPECT = "non_functional";
// The fixture's `local.yaml` declares `.code-repo` as its only code repo.
const CODE_FILE = path.join(".code-repo", "aond_seed_impl.py");
const FIGURE = /^(?:code|tests) (\d+)% \((\d+) of (\d+)\)$/;

async function call(name: string, args: Record<string, unknown>): Promise<Record<string, unknown>> {
  return JSON.parse(await mcpCallTool(readPorts().mcpPort, name, args));
}

/** Appends one passed verify record for `DATA_ID` to the fixture journal (no MCP tool writes one). */
function journalPassedVerify(projectDir: string): void {
  const result = spawnSync(
    pythonBin(),
    [
      "-c",
      `
import sys
from src.journal.writer import JournalWriter
from src.tracing import bind_process_project
bind_process_project(sys.argv[1])
JournalWriter(sys.argv[1]).append(
    "task/verify",
    {"task_id": "AOND-TASK-1", "attempt": 1, "verdict": "pass", "failed_ac": []},
    elements=[sys.argv[2]],
)
`,
      projectDir,
      DATA_ID,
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

test.beforeAll(async () => {
  const { projectDir } = readPorts();
  for (const id of [DATA_ID, EMPTY_ID]) await call("delete_element", { element_id: id, force: true }).catch(() => {});
  fs.writeFileSync(path.join(projectDir, CODE_FILE), `# @implements ${DATA_ID}\ndef aond_seed():\n    return True\n`);
  for (const args of [
    {
      id: DATA_ID, aspect: DATA_ASPECT, element_type: "entity", title: "No-data seed: marked and verified entity",
      attributes: { acceptance: [{ id: "AC-1", kind: "code", command: "true", expected: "Exits successfully." }] },
    },
    { id: EMPTY_ID, aspect: EMPTY_ASPECT, element_type: "requirement", title: "No-data seed: requirement without code or test" },
  ]) {
    const result = await call("write_element", {
      project_key: "se", project_path: projectDir, intent: "create", status: "confirmed", derived_from: [], ...args,
    });
    expect(result.status, `seed ${args.id}: ${JSON.stringify(result)}`).not.toBe("error");
  }
  journalPassedVerify(projectDir);
});

test.afterAll(async () => {
  fs.rmSync(path.join(readPorts().projectDir, CODE_FILE), { force: true });
  for (const id of [DATA_ID, EMPTY_ID]) await call("delete_element", { element_id: id, force: true });
});

const row = (page: Page, aspect: string) => page.locator(`${ROOT} [data-testid="aspect-health-row"][data-aspect="${aspect}"]`);
const node = (page: Page, aspect: string) => page.locator(`${ROOT} [data-testid="aspect-overview-node"][data-aspect="${aspect}"]`);

/** The code and tests figures of one aspect's health row. */
async function figures(page: Page, aspect: string): Promise<{ code: string; tests: string }> {
  const r = row(page, aspect);
  return {
    code: ((await r.getByTestId("aspect-health-code").textContent()) ?? "").trim(),
    tests: ((await r.getByTestId("aspect-health-tests").textContent()) ?? "").trim(),
  };
}

async function expectSeededFigures(page: Page): Promise<{ data: { code: string; tests: string }; empty: { code: string; tests: string } }> {
  // The figures arrive with run_metrics after the rows render; wait for real counts.
  for (const k of ["code", "tests"]) {
    await expect(row(page, DATA_ASPECT).getByTestId(`aspect-health-${k}`)).toHaveText(FIGURE);
  }
  const data = await figures(page, DATA_ASPECT);
  for (const text of [data.code, data.tests]) {
    const m = text.match(FIGURE)!;
    expect(Number(m[1]), `${DATA_ASPECT}: "${text}"`).toBeGreaterThan(0);
    expect(Number(m[2]), `${DATA_ASPECT}: "${text}"`).toBeGreaterThan(0);
  }
  await expect(row(page, EMPTY_ASPECT).getByTestId("aspect-health-code")).toHaveText("code no data");
  await expect(row(page, EMPTY_ASPECT).getByTestId("aspect-health-tests")).toHaveText("tests no data");
  const empty = await figures(page, EMPTY_ASPECT);

  const emptyNode = node(page, EMPTY_ASPECT);
  await expect(emptyNode).toHaveCount(1);
  await expect(emptyNode).toHaveClass(/health-nodata/);
  await expect(emptyNode).not.toHaveClass(/health-hole/);
  await expect(emptyNode.locator("text")).toContainText("no data");
  const dataNode = node(page, DATA_ASPECT);
  await expect(dataNode).toHaveCount(1);
  await expect(dataNode).not.toHaveClass(/health-nodata/);
  return { data, empty };
}

test.describe("aspect overview no data @aspect-overview-no-data", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("WID-086 marked and verified aspect has figures, an aspect without data is no data, the trace map agrees", async ({ page }, testInfo) => {
    await openView(page, "overview");
    await expect(page.locator(`${ROOT} [data-testid="aspect-overview-node"]`).first()).toBeVisible();
    const overview = await expectSeededFigures(page);
    await page.screenshot({ path: testInfo.outputPath("aspect-overview-no-data.png") });

    // SCR-009: the trace map is `?view=trace`; with nothing selected it renders the same overview
    // with the same figures. Run × image draws no design-time bars (WID-098), so it is not compared.
    await openView(page, "trace");
    await expect(page.locator(`${ROOT} [data-testid="aspect-overview-node"], [data-spec-id="WID-126"]`).first()).toBeVisible();
    // REQ-206: Atlas may replace the trace map; compare only when it is the aspect overview.
    if (await page.locator(ROOT).count()) {
      expect(await expectSeededFigures(page)).toEqual(overview);
    } else {
      testInfo.annotations.push({ type: "trace-map", description: "Atlas Traces (WID-126) replaces the trace map; no aspect overview to compare" });
    }
  });
});
