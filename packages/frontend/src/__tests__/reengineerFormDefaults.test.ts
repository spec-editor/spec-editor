/**
 * @implements COM-1705 — the reengineer form (absolute-path wording, default
 * phases checked, header action on a registry-less project, progress view
 * after submit) lives in the Cycle plugin's UI package. The shell has no
 * copy of it, so this suite runs the plugin's own `reengineer_form_defaults`
 * tests; it is skipped where the plugin tree is absent (OSS-only checkout).
 */
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const PLUGIN_UI = join(fileURLToPath(new URL("../../../..", import.meta.url)), "plugins", "cycle", "ui");

describe.skipIf(!existsSync(join(PLUGIN_UI, "package.json")))("COM-1705", () => {
  it("reengineer_form_defaults: absolute-path wording and default phases checked; no Element not found after submit", () => {
    const { status, stdout, stderr } = spawnSync(
      "npx",
      ["vitest", "run", "-t", "reengineer_form_defaults"],
      { cwd: PLUGIN_UI, encoding: "utf8", env: { ...process.env, CI: "1", NO_COLOR: "1", FORCE_COLOR: "0" } },
    );
    const output = `${stdout}${stderr}`;
    expect(output, output).toMatch(/Tests\s+\d+ passed/);
    expect(status, output).toBe(0);
  }, 120_000);
});
