import fs from "node:fs";
import path from "node:path";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { initCleanProject, parseTool, specEditor } from "./existing-project.js";
import { mcpCallTool, openView, readPorts, step } from "./helpers.js";

/**
 * Upgrade path from the free version to the paid one: a project made by the free `init`
 * gets an element, the plugin is added, the engine runs, and the delivery board opens
 * on the element without a console error (the console guard fails the test on one).
 *
 * @implements COM-2215
 */
test("free init, add element, add plugin, engine running: the delivery board shows the element @free-to-paid-upgrade @mcp-write-delete", async ({ page, stand }) => {
  const title = "Upgrade path module";

  // Free version: init, then an element through the CLI.
  const project = initCleanProject(stand.runDir, "free-project");
  expect(fs.existsSync(path.join(project, "methodology.yaml"))).toBe(true);
  const added = specEditor(stand.runDir, ["element", "add", "--type", "module", "--title", title, "-p", project, "--json"]);
  expect(added.status, added.stdout + added.stderr).toBe(0);

  // Plugin added: the plugin inventory lists it.
  const plugins = specEditor(stand.runDir, ["plugins", "list", "-p", project]);
  expect(plugins.status, plugins.stdout + plugins.stderr).toBe(0);

  // The stand's engine (plugin loaded) is running and serves the element. The board lists
  // work, so the element it gets is a source (a bare module has no card until it is planned).
  const { mcpPort, projectDir } = readPorts();
  const status = parseTool(await mcpCallTool(mcpPort, "pipeline_status", {}));
  expect(JSON.stringify(status), "engine answers").not.toMatch(/"status":\s*"error"/);
  const written = parseTool(await mcpCallTool(mcpPort, "write_element", {
    // The stand's engine refuses a write without both project identities (COM-1626).
    project_key: "se", project_path: projectDir,
    intent: "create", aspect: "sources", element_type: "source", title, content: title, derived_from: [],
  }));
  const id = String(written.id ?? written.element_id ?? "");
  expect(id, JSON.stringify(written)).not.toBe("");

  try {
    await openView(page, "board");
    await expect(page.getByTestId("delivery-board")).toBeVisible();
    await expect(page.getByTestId("delivery-board")).toContainText(id, { timeout: 30_000 });
    await step(page, null, "delivery-board-with-element");
  } finally {
    await mcpCallTool(mcpPort, "delete_element", { project_key: "se", project_path: projectDir, element_id: id, force: true });
  }
});
