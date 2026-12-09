import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { killProcessGroup, trackServerPid } from "../processGroup.js";
import { pythonBin, REPO_ROOT } from "../stand.js";

/**
 * @implements COM-2056
 * @implements COM-2057
 *
 * Two projects of one installation, driven only through the CLI in their own
 * folders with no project or port variable: init records distinct ports, the
 * second init leaves the first record unchanged, and each project's web
 * interface serves its own model on its own port.
 *
 * `spec-editor ui` serves the production page built by global setup through
 * SPEC_EDITOR_FRONTEND_DIR, as zz-diag-ui does: left to export the checkout,
 * `npm run export` waits on runs/.run.lock, which this e2e run holds, so
 * neither web interface ever started.
 */
const cli = path.join(path.dirname(pythonBin()), "spec-editor");

function cleanEnv(home: string): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = { ...process.env, HOME: home };
  for (const name of Object.keys(env)) if (name.startsWith("SPEC_EDITOR_")) delete env[name];
  return env;
}

function readRegistry(home: string): Record<string, any> {
  return JSON.parse(fs.readFileSync(path.join(home, ".spec-editor", "projects.json"), "utf8"));
}

function recordOf(home: string, folder: string): any {
  const real = fs.realpathSync(folder);
  const record = Object.values(readRegistry(home)).find((r: any) => r && r.path === real);
  expect(record, `registry record for ${real}`).toBeTruthy();
  return record;
}

async function capabilities(port: number): Promise<any> {
  const response = await fetch(`http://127.0.0.1:${port}/capabilities`);
  expect(response.ok).toBe(true);
  return response.json();
}

test("second project gets its own ports and web interface @second-project", async ({}, testInfo) => {
  test.setTimeout(300_000);
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "se-second-project-"));
  const home = path.join(root, "home");
  fs.mkdirSync(home, { recursive: true });
  const env = cleanEnv(home);
  const children: ChildProcess[] = [];
  const folders = ["first", "second"].map((name) => {
    const dir = path.join(root, name);
    fs.mkdirSync(dir, { recursive: true });
    return dir;
  });

  try {
    const records: any[] = [];
    for (const folder of folders) {
      const init = spawnSync(cli, ["init", "--non-interactive", "--methodology", "waterfall"], {
        cwd: folder, env, encoding: "utf8", timeout: 120_000,
      });
      expect(init.status, `${init.stdout}\n${init.stderr}`).toBe(0);
      const record = recordOf(home, folder);
      expect(record.ports.mcp).toBeGreaterThanOrEqual(4000);
      expect(record.ports.ui).toBeGreaterThanOrEqual(4000);
      records.push(structuredClone(record));
      if (records.length === 1) continue;
      // Distinct ports, and the first record is exactly what it was.
      const first = records[0].ports;
      const second = records[1].ports;
      expect(new Set([first.mcp, first.ui, second.mcp, second.ui]).size).toBe(4);
      expect(recordOf(home, folders[0])).toEqual(records[0]);
      expect(records[1].home).not.toBe(true);
    }

    const frontend = path.join(REPO_ROOT, "packages", "frontend");
    const bundle = testInfo.outputPath("ui-bundle");
    fs.mkdirSync(path.join(bundle, "_next"), { recursive: true });
    fs.copyFileSync(path.join(frontend, ".next", "server", "pages", "index.html"), path.join(bundle, "index.html"));
    fs.symlinkSync(path.join(frontend, ".next", "static"), path.join(bundle, "_next", "static"), "dir");

    for (const [index, folder] of folders.entries()) {
      const log = fs.openSync(path.join(testInfo.outputPath(`ui-${index}.log`)), "a");
      const child = spawn(cli, ["ui", "--no-open"], {
        cwd: folder, env: { ...env, SPEC_EDITOR_FRONTEND_DIR: bundle }, detached: true, stdio: ["ignore", log, log],
      });
      fs.closeSync(log);
      if (child.pid) trackServerPid(child.pid);
      children.push(child);
    }

    for (const [index, folder] of folders.entries()) {
      const ports = records[index].ports;
      await expect.poll(async () => {
        try {
          return (await capabilities(ports.ui)).project?.path;
        } catch {
          return null;
        }
      }, { timeout: 90_000, message: `web interface ${index} on ${ports.ui}` }).toBe(fs.realpathSync(folder));
      const direct = await capabilities(ports.mcp);
      expect(direct.project.path).toBe(fs.realpathSync(folder));
    }

    // agents start must read the same recorded ports (no 8088 fallback).
    const agents = spawnSync(cli, ["agents", "start"], {
      cwd: folders[1], env, encoding: "utf8", timeout: 120_000,
    });
    expect(agents.status, `${agents.stdout}\n${agents.stderr}`).toBe(0);
    expect(recordOf(home, folders[1]).ports).toEqual(records[1].ports);
  } finally {
    for (const child of children) if (child.pid) await killProcessGroup(child.pid);
    for (const folder of folders) {
      spawnSync(cli, ["agents", "stop"], { cwd: folder, env: cleanEnv(path.join(root, "home")), timeout: 30_000 });
    }
    fs.rmSync(root, { recursive: true, force: true });
  }
});
