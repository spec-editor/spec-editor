import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { expect } from "@playwright/test";
import { pythonBin, REPO_ROOT } from "../stand.js";

/** Top-level modules of the sample code project; reengineering must yield a component for each. */
export const SAMPLE_MODULES = ["billing", "catalog", "orders"];

/** A small sample code project: one package per top-level module. */
export function writeSampleCodeProject(dir: string): void {
  for (const name of SAMPLE_MODULES) {
    fs.mkdirSync(path.join(dir, name), { recursive: true });
    fs.writeFileSync(path.join(dir, name, "__init__.py"), `def ${name}_entry():\n    return "${name}"\n`);
  }
}

/** Runs `spec-editor <args>` from a clean home, so nothing of the developer's installation leaks in. */
export function specEditor(runDir: string, args: string[], env: NodeJS.ProcessEnv = {}) {
  const home = path.join(runDir, "home");
  fs.mkdirSync(home, { recursive: true });
  return spawnSync(pythonBin(), ["-m", "src.main", ...args], {
    cwd: REPO_ROOT,
    encoding: "utf8",
    timeout: 120_000,
    env: { ...process.env, SPEC_EDITOR_HOME: home, PYTHONDONTWRITEBYTECODE: "1", ...env },
  });
}

/** Installs into a clean environment: a new project directory initialised by the CLI. */
export function initCleanProject(runDir: string, name: string, env: NodeJS.ProcessEnv = {}): string {
  const project = path.join(runDir, name);
  const init = specEditor(runDir, ["init", "--non-interactive", "--methodology", "waterfall", "-p", project], env);
  expect(init.status, init.stdout + init.stderr).toBe(0);
  return project;
}

/** Parses an MCP tool answer; a plain-text answer is returned as `{ raw }`. */
export function parseTool(answer: string): Record<string, any> {
  try {
    return JSON.parse(answer);
  } catch {
    return { raw: answer };
  }
}

/**
 * Runs run_validate / run_metrics / list_aspect(modules) in-process against `project` (the stand's MCP
 * transport is pinned to the fixture project, so it cannot read a project created by the scenario).
 * @implements COM-2020
 * @implements COM-2018
 */
export function readModel(runDir: string, project: string, env: NodeJS.ProcessEnv = {}): {
  validate: { passed: boolean; errors: Array<{ message: string }> };
  metrics: Record<string, any>;
  total_elements: number;
  modules: string[];
} {
  const code = `
import asyncio, json, sys
from pathlib import Path
from src.tracing import bind_process_project
from src.storage.filesystem import FilesystemStorage
from src.config.methodology import load_methodology
from src.agents.tools import run_validate_tool, run_metrics_tool
project = Path(sys.argv[1]); bind_process_project(project)
storage = FilesystemStorage(project)
methodology = load_methodology(project / "methodology.yaml")
validate = asyncio.run(run_validate_tool(storage, methodology))
metrics = asyncio.run(run_metrics_tool(storage, None, "*"))
modules = [e.title + " " + e.id for e in storage.list_aspect("modules")]
total = asyncio.run(run_metrics_tool(storage, None, None))["total_elements"]
print("E2E_RESULT=" + json.dumps({"validate": validate, "metrics": metrics, "total_elements": total, "modules": modules}, default=str))
`;
  const result = spawnSync(pythonBin(), ["-c", code, project], {
    cwd: REPO_ROOT,
    encoding: "utf8",
    timeout: 120_000,
    env: { ...process.env, SPEC_EDITOR_PROJECT: project, SPEC_EDITOR_HOME: path.join(runDir, "home"), PYTHONDONTWRITEBYTECODE: "1", ...env },
  });
  expect(result.status, result.stderr).toBe(0);
  const line = result.stdout.split("\n").find((value) => value.startsWith("E2E_RESULT="));
  expect(line, result.stdout).toBeTruthy();
  return JSON.parse(line!.slice("E2E_RESULT=".length));
}

/**
 * Reads the run of a reengineer task from `project`: the task the queue lists (its status shows it was
 * claimed and finished by a worker) and the journal lines that mention reengineering.
 */
export function readRun(runDir: string, project: string): {
  tasks: Array<{ task_id: string; status: string }>;
  journal: string[];
} {
  const code = `
import json, sys
from pathlib import Path
from src.mcp.system_tools import handle_system_command
project = Path(sys.argv[1])
listing = handle_system_command({"command": "list_tasks", "project_path": str(project), "role": "reengineer", "limit": 0})
lines = [
    line
    for file in sorted((project / "journal").rglob("*.jsonl"))
    for line in file.read_text(encoding="utf8").splitlines()
    if "reengineer" in line
]
print("E2E_RUN=" + json.dumps({"tasks": listing.get("items") or [], "journal": lines}, default=str))
`;
  const result = spawnSync(pythonBin(), ["-c", code, project], {
    cwd: REPO_ROOT,
    encoding: "utf8",
    timeout: 120_000,
    env: { ...process.env, SPEC_EDITOR_PROJECT: project, SPEC_EDITOR_HOME: path.join(runDir, "home"), PYTHONDONTWRITEBYTECODE: "1" },
  });
  expect(result.status, result.stderr).toBe(0);
  const line = result.stdout.split("\n").find((value) => value.startsWith("E2E_RUN="));
  expect(line, result.stdout).toBeTruthy();
  return JSON.parse(line!.slice("E2E_RUN=".length));
}
