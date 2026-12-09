import { spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import path from "node:path";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { readPorts } from "./helpers.js";
import { killProcessGroup, trackServerPid } from "../processGroup.js";
import { pythonBin, REPO_ROOT } from "../stand.js";
import { fixtureProjectHeaders } from "../fixture-project.js";

// The installed plugin owns the scripted model; this suite owns the browser
// flow and uses its production frontend build.
const pluginsDir = path.join(REPO_ROOT, "plugins");
const fixture = fs.existsSync(pluginsDir)
  ? fs.readdirSync(pluginsDir, { withFileTypes: true })
    .filter((entry) => entry.isDirectory())
    .map((entry) => path.join(pluginsDir, entry.name, "e2e/fixtures/reengineer"))
    .find((dir) => fs.existsSync(path.join(dir, "server.py")))
  : undefined;
test.skip(!fixture, "the reengineer fixture requires its installed plugin");
// @implements REQ-213 — this test's separate fixture has its own project identity.
test.use({
  extraHTTPHeaders: async ({}, use, testInfo) => {
    await use(fixtureProjectHeaders(testInfo.outputPath("stand", "project"), "reengineer-e2e"));
  },
});

async function freePort(): Promise<number> {
  const server = net.createServer();
  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  const port = (server.address() as net.AddressInfo).port;
  await new Promise<void>((resolve) => server.close(() => resolve()));
  return port;
}

for (const outcome of ["ok", "failed"] as const) {
  /** @implements COM-1702 @implements COM-1703 @implements COM-1705 @implements WID-093 */
  test(`reengineer form ${outcome === "ok" ? "writes elements" : "reports zero-element failure"} on a new project @reengineer-new-project`, async ({ page, request }, testInfo) => {
    test.setTimeout(120_000);
    const stand = testInfo.outputPath("stand");
    const project = path.join(stand, "project");
    const code = path.join(stand, "code");
    fs.mkdirSync(stand, { recursive: true });
    fs.cpSync(path.join(fixture!, "code"), code, { recursive: true });
    const port = await freePort();
    const children: ChildProcess[] = [];
    const start = (mode: string) => {
      const log = fs.openSync(path.join(stand, `${mode}.log`), "a");
      try {
        const child = spawn(pythonBin(), [
          path.join(fixture!, "server.py"), mode, project, String(port),
        ], {
          cwd: REPO_ROOT, detached: true, stdio: ["ignore", log, log],
          env: {
            ...process.env,
            SPEC_EDITOR_HOME: path.join(stand, "home"),
            SPEC_EDITOR_LOOP_STATE_DIR: path.join(stand, "loops"),
            // Fixture servers default to file://<project>/tasks and refuse an inherited address.
            SPEC_EDITOR_QUEUE_URL: "",
            SPEC_EDITOR_PROJECT: "",
            SPEC_EDITOR_PLUGINS_PATH: pluginsDir,
            // The page's origin is the one the fixture server must answer (COM-2251).
            REENGINEER_E2E_UI_PORT: new URL(readPorts().baseUrl).port,
          },
        });
        if (child.pid) trackServerPid(child.pid);
        children.push(child);
        return child;
      } finally {
        fs.closeSync(log);
      }
    };
    async function tool(name: string, args: Record<string, unknown> = {}): Promise<any> {
      const response = await request.post(`http://127.0.0.1:${port}/mcp`, {
        data: { jsonrpc: "2.0", id: 1, method: "tools/call", params: { name, arguments: args } },
      });
      expect(response.ok()).toBe(true);
      const body = await response.json();
      expect(body.error).toBeUndefined();
      expect(body.result.isError).not.toBe(true);
      return JSON.parse(body.result.content[0].text);
    }

    const consoleErrors: string[] = [];
    page.on("console", (message) => {
      if (message.type() === "error") consoleErrors.push(`${message.text()} ${message.location().url}`);
    });
    try {
      const server = start("server");
      await expect.poll(async () => {
        if (server.exitCode !== null) throw new Error(fs.readFileSync(path.join(stand, "server.log"), "utf8"));
        return request.get(`http://127.0.0.1:${port}/`).then(() => true).catch(() => false);
      }, { timeout: 60_000 }).toBe(true);
      expect(fs.existsSync(path.join(project, "agents.yaml"))).toBe(false);
      expect((await tool("list_all_elements")).elements).toEqual([]);

      // Use the production frontend with this test's isolated, empty project.
      await page.addInitScript((mcpPort) => {
        (window as any).__SPEC_EDITOR_MCP_PORT__ = mcpPort;
      }, port);
      await page.goto(`${readPorts().baseUrl}?time=design&media=text`);
      const action = page.getByTestId("reengineer-shortcut");
      await expect(action).toBeVisible();
      await expect(action).toBeEnabled();
      await action.click();
      const form = page.getByTestId("run-agent-form");
      await expect(form).toContainText("absolute path");
      await expect(form.getByText("Enter the absolute path on the server. Use . for this project’s directory.")).toBeVisible();
      for (const phase of ["structure", "devops", "api", "ui"]) {
        await expect(page.getByTestId(`run-agent-phase-${phase}`)).toBeChecked();
      }
      await form.getByRole("textbox", { name: "Code directory (absolute path)", exact: true }).fill(code);
      await page.getByTestId("run-agent-submit").click();
      await expect(form).toHaveCount(0);
      const dialog = page.getByRole("dialog", { name: "Reengineer progress" });
      await expect(dialog).toBeVisible();
      const progress = dialog.getByTestId("task-log");
      await expect(progress).toBeVisible();
      await expect(progress.getByTestId("task-log-status")).toHaveText("queued");
      const taskId = ((await progress.locator("h4").textContent()) ?? "").replace(/^Task /, "");
      const queued = await tool("spec_editor_system", { command: "list_tasks" });
      expect(queued.items).toContainEqual(expect.objectContaining({ id: taskId, role: "reengineer" }));
      const taskFile = path.join(project, "tasks/reengineer/pending", `${taskId}.json`);
      expect(JSON.parse(fs.readFileSync(taskFile, "utf8")).payload).toMatchObject({
        code_dir: code, deep: false, phases: ["structure", "devops", "api", "ui"],
      });

      // Default execution roles consume the real queue; only the model is scripted.
      const loop = start(outcome === "ok" ? "loop" : "loop-zero");
      await expect.poll(() => {
        if (loop.exitCode !== null) throw new Error(fs.readFileSync(path.join(stand, outcome === "ok" ? "loop.log" : "loop-zero.log"), "utf8"));
        return loop.pid !== undefined;
      }).toBe(true);
      const elementsWritten = outcome === "ok" ? 6 : 0;
      await expect(progress.getByTestId("task-log-elements-written")).toHaveText(String(elementsWritten), { timeout: 60_000 });
      await expect(progress.getByTestId("task-log-status")).toHaveText(outcome);
      // The worker journals task/done (no run id) after run/end; read it from the journal.
      const journaled = async (kinds: string[]) =>
        (await tool("journal_query", { kinds, limit: 200, order: "asc" })).events as any[];
      await expect.poll(async () => {
        const done = await journaled(["task/done"]);
        return done.find((event) => event.payload?.task_id === taskId)?.payload;
      }, { timeout: 60_000 }).toMatchObject({ status: outcome, elements_written: elementsWritten });
      const events = await journaled([
        "reengineer/file_tree", "reengineer/search_code", "reengineer/read_file", "run/end", "task/done",
      ]);
      expect(new Set(events.map((event) => event.kind))).toEqual(new Set([
        "reengineer/file_tree", "reengineer/search_code", "reengineer/read_file", "run/end", "task/done",
      ]));
      for (const kind of ["run/end", "task/done"]) {
        expect(events).toContainEqual(expect.objectContaining({
          kind, payload: expect.objectContaining({
            status: outcome, elements_written: elementsWritten,
            ...(outcome === "failed" ? { reason: "reengineer wrote zero elements" } : {}),
          }),
        }));
      }
      if (outcome === "ok") {
        for (const [id, aspect, elementType, source] of [
          ["MOD-001", "modules", "module", "app/routes.py:1"],
          ["MOD-002", "modules", "module", "app/service.py:1"],
          ["IMP-001", "implementation", "code_artifact", "app/routes.py:4"],
          ["SEC-001", "user_interface", "section", "ui/index.html:1"],
          ["SCR-001", "user_interface", "screen", "ui/index.html:1"],
          ["IMP-002", "implementation", "code_artifact", "ui/index.html:1"],
        ]) {
          const element = await tool("read_element", { element_id: id });
          expect(element).toMatchObject({ aspect, element_type: elementType, status: "confirmed", provenance: { source } });
        }
        const api = await tool("read_element", { element_id: "MOD-001" });
        expect(api.relationships.depends_on).toContainEqual(expect.objectContaining({ target: "MOD-002" }));
        for (const [implementationId, target] of [["IMP-001", "MOD-001"], ["IMP-002", "SCR-001"]]) {
          const implementation = await tool("read_element", { element_id: implementationId });
          expect(implementation.relationships.implements).toContainEqual(expect.objectContaining({ target }));
        }
        expect(await tool("read_element", { element_id: "SCR-001" })).toMatchObject({ parent: "SEC-001" });
      } else {
        await expect(progress.getByTestId("task-log-reason")).toHaveText("reengineer wrote zero elements");
        expect((await tool("list_all_elements")).elements).toEqual([]);
      }
      await expect(page.getByText("Element not found")).toHaveCount(0);
      await expect(page.locator(".edit-form-error-banner, .error-state")).toHaveCount(0);
      expect(consoleErrors).toEqual([]);
      await testInfo.attach("reengineer-progress", { body: await page.screenshot(), contentType: "image/png" });
      await dialog.getByRole("button", { name: "Close progress" }).click();
      await expect(dialog).toHaveCount(0);
    } finally {
      await Promise.all(children.map((child) => child.pid ? killProcessGroup(child.pid) : Promise.resolve()));
    }
  });
}
