import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { readPorts } from "./helpers.js";

/**
 * @export-user-manual — «Export → User manual» on a detailed scenario: the
 * dialog offers md/html/pdf and the screenshots option, and the html it
 * downloads equals the CLI `spec-editor export manual` for the same scope.
 *
 * @implements WID-118
 */
const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const SCOPE = "DSC-029";

test("@export-user-manual html download equals the CLI export", async ({ page }, testInfo) => {
  const ports = readPorts();
  await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${ports.mcpPort};`);
  await page.goto(`${ports.baseUrl}?element=${SCOPE}&time=design&media=text&window=24h`, { waitUntil: "load", timeout: 90_000 });
  await page.getByTestId("element-card-overflow-btn").first().waitFor({ state: "visible", timeout: 30_000 });

  await test.step("open the Export → User manual dialog", async () => {
    await page.getByTestId("element-card-overflow-btn").first().click();
    await page.getByTestId("edit-detail-export-manual-btn").click();
    const dialog = page.getByTestId("manual-export-dialog");
    await expect(dialog).toBeVisible();
    for (const f of ["md", "html", "pdf"]) await expect(page.getByTestId(`manual-export-format-${f}`)).toBeVisible();
    await expect(page.getByTestId("manual-export-screenshots")).toBeVisible();
    await dialog.screenshot({ path: testInfo.outputPath("export-user-manual-dialog.png") });
  });

  const downloaded = await test.step("download the html manual", async () => {
    await page.getByTestId("manual-export-format-html").check();
    const [download] = await Promise.all([page.waitForEvent("download"), page.getByTestId("manual-export-run").click()]);
    return fs.readFileSync((await download.path())!, "utf8");
  });

  const py = fs.existsSync(path.join(REPO_ROOT, ".venv", "bin", "python")) ? path.join(REPO_ROOT, ".venv", "bin", "python") : "python3";
  const out = testInfo.outputPath("cli-manual.html");
  const cli = spawnSync(py, ["-m", "src", "export", "manual", "-p", ports.projectDir, "--scope", SCOPE, "--format", "html", "-o", out], {
    cwd: REPO_ROOT,
    encoding: "utf8",
    env: { ...process.env, SPEC_EDITOR_PLUGINS_PATH: path.join(REPO_ROOT, "plugins") },
  });
  expect(cli.status, cli.stderr).toBe(0);
  expect(downloaded).toBe(fs.readFileSync(out, "utf8"));
});
