import fs from "node:fs";
import net from "node:net";
import path from "node:path";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { initCleanProject, readModel, specEditor, writeSampleCodeProject } from "./existing-project.js";
import { fixtureProjectHeaders } from "../fixture-project.js";
import { pythonBin, REPO_ROOT, spawnLogged } from "../stand.js";
import { killProcessGroup } from "../processGroup.js";

/**
 * Manual path of the existing-code-project guide: install without the plugin, the user gets a valid
 * empty model to fill by hand, checks it and opens it in the UI.
 *
 * @implements COM-2020
 * @implements COM-2018
 */
test("existing code project without the plugin: valid empty model, opened in the UI @existing_project_without_plugin", async ({ page, stand }) => {
  test.setTimeout(120_000);
  const code = path.join(stand.runDir, "sample-code");
  writeSampleCodeProject(code);
  const withoutPlugins = { SPEC_EDITOR_PLUGINS_PATH: path.join(stand.runDir, "no-plugins") };
  const project = initCleanProject(stand.runDir, "manual-project", withoutPlugins);

  const validate = specEditor(stand.runDir, ["validate", "-p", project], withoutPlugins);
  expect(validate.status, validate.stdout + validate.stderr).toBe(0);

  // A fresh install holds no element at all: run_validate has nothing to report.
  const model = readModel(stand.runDir, project, withoutPlugins);
  expect(model.validate.errors).toEqual([]);
  expect(model.total_elements).toBe(0);
  // The empty model holds no component for the sample's modules: the user fills it by hand.
  expect(model.modules).toEqual([]);

  // @implements COM-2020 @implements COM-2018 — open the model just validated,
  // served without plugins, rather than the worker's populated fixture model.
  // @implements COM-2056 — the worker's registry already holds the stand UI port
  // for the fixture project; a port belongs to one project, so this server
  // records it in a registry of its own.
  const socket = net.createServer();
  await new Promise<void>((resolve, reject) => {
    socket.once("error", reject);
    socket.listen(0, "127.0.0.1", resolve);
  });
  const port = (socket.address() as net.AddressInfo).port;
  await new Promise<void>((resolve, reject) => socket.close(error => error ? reject(error) : resolve()));
  const server = spawnLogged(stand.runDir, "manual-mcp", pythonBin(), ["-c", `
import sys
from src.config.project_registry import record_project_port, registry_home
from src.mcp.server import mcp_server
record_project_port(registry_home(), "manual-project", "ui", int(sys.argv[3]))
mcp_server(path=sys.argv[1], transport="http", port=int(sys.argv[2]), host="127.0.0.1", key="manual-project")
`, project, String(port), String(stand.frontendPort)], {
    cwd: REPO_ROOT,
    env: { ...process.env, SPEC_EDITOR_HOME: path.join(stand.runDir, "manual-home"),
      SPEC_EDITOR_PROJECT: project, SPEC_EDITOR_PLUGINS_PATH: path.join(stand.runDir, "no-plugins"),
      SPEC_EDITOR_QUEUE_URL: "", SPEC_EDITOR_LOOP_STATE_DIR: path.join(stand.runDir, "manual-loops") },
  });
  try {
    const headers = fixtureProjectHeaders(project, "manual-project");
    // @implements COM-2020 -- readiness is the server's MCP health check (GET /mcp);
    // without plugins or a Planka token, `/` is the proxy catch-all and answers 404.
    await expect.poll(async () => {
      if (server.exitReason()) throw new Error(fs.readFileSync(server.logFile, "utf8"));
      return page.request.get(`http://127.0.0.1:${port}/mcp`, { headers }).then(response => response.ok()).catch(() => false);
    }, { timeout: 60_000 }).toBe(true);
    await page.context().setExtraHTTPHeaders(headers);
    await page.addInitScript(mcpPort => { (window as any).__SPEC_EDITOR_MCP_PORT__ = mcpPort; }, port);
    await page.goto(`${stand.baseUrl}?time=design&media=text&view=diagram`);
    await expect(page.getByTestId("view-diagram")).toBeVisible();
    await expect(page.locator(".tree-loading")).toHaveCount(0);
    await expect(page.locator(".element-item")).toHaveCount(0);
    await expect(page.getByTestId("reengineer-shortcut")).toHaveCount(0);
    await expect(page.locator(".error-state")).toHaveCount(0);
  } finally {
    // Leave the page before the server dies: a poll or plugin fetch that hits the stopped
    // server would otherwise reach the console guard as a plugin load failure (REQ-160).
    await page.goto("about:blank").catch(() => undefined);
    await killProcessGroup(server.pid);
  }
});
