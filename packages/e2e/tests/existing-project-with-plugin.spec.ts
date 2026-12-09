import path from "node:path";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";
import { initCleanProject, readModel, readRun, SAMPLE_MODULES, specEditor, writeSampleCodeProject } from "./existing-project.js";

/**
 * Plugin path of the existing-code-project guide: install, connect a sample code project, reengineer,
 * check the produced model (no orphans, a component per top-level module) and open it in the UI.
 * Reengineering runs the agents, so the scenario needs E2E_REENGINEER_LIVE=1 (a configured LLM provider).
 *
 * The project is made by init and no `agents start` precedes the command: it starts the execution contour itself
 * (COM-1704). Besides the exit code the scenario checks the task was claimed and finished, and the journal holds the run.
 *
 * @implements COM-1704
 * @implements COM-2019
 * @implements COM-2018
 */
test("existing code project with the plugin: reengineered model is valid and opened in the UI @existing_project_with_plugin", async ({ page, stand }) => {
  test.skip(!process.env.E2E_REENGINEER_LIVE, "reengineering needs a live LLM provider (E2E_REENGINEER_LIVE=1)");
  test.setTimeout(30 * 60_000);
  const code = path.join(stand.runDir, "sample-code");
  writeSampleCodeProject(code);
  const project = initCleanProject(stand.runDir, "reengineered-project");

  const queued = specEditor(stand.runDir, ["reengineer", code, "-p", project, "--json"]);
  expect(queued.status, queued.stdout + queued.stderr).toBe(0);

  const run = readRun(stand.runDir, project);
  expect(run.tasks.map((task) => task.status), JSON.stringify(run.tasks)).toContain("done");
  expect(run.journal.length, "the journal holds the reengineer run").toBeGreaterThan(0);

  const model = readModel(stand.runDir, project);
  expect(model.validate.passed, JSON.stringify(model.validate.errors)).toBe(true);
  expect(model.metrics.uncovered_count ?? 0).toBe(0);
  const modules = model.modules.join(" ").toLowerCase();
  for (const name of SAMPLE_MODULES) expect(modules).toContain(name);

  await openView(page, "diagram");
});
