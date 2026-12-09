import path from "node:path";

/** Matches the project.yaml written by scripts/e2e_fixture.py. */
export const FIXTURE_PROJECT_KEY = "se";

/** @implements REQ-220 — a worker's fixture project copy lives in its own run folder. */
export function fixtureProjectDir(workerRunDir: string): string {
  return path.join(workerRunDir, "project");
}

/** @implements REQ-213 @implements REQ-220 — scope both browser and direct MCP requests to the worker's fixture. */
export function fixtureProjectHeaders(projectDir: string, projectKey = FIXTURE_PROJECT_KEY): Record<string, string> {
  return { "X-Project-Key": projectKey, "X-Project-Path": projectDir };
}
