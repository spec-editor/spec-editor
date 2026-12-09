import { spawnSync } from "node:child_process";
import { copyFileSync, mkdirSync, mkdtempSync, readdirSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, it } from "vitest";

const here = path.dirname(fileURLToPath(import.meta.url));
const runner = path.join(here, "bug937-coverage.mjs");

// The operator's file sets, checked against actual Playwright collection rather
// than the runner's arguments. s53 belongs to both E3 and E5.
const points = [
  ["E1", ["s52-interaction-diagram", "s65-interaction-scenario-auto"]],
  ["E2", ["s31-main-screen", "run-axis-switcher", "run-dynamic", "run-image-lifecycle-single-tablist", "s25-element-view-axis-screenshots"]],
  ["E3", ["s01-trace-map", "s53-aspect-views", "atlas-e2e-migration", "run-image-trace", "s89-register-view-replace"]],
  ["E4", ["run-text-log"]],
  ["E5", ["s33-aspect-overview", "s43-aspect-overview-drawn", "s53-aspect-views"]],
  ["E6", ["atlas-host-toolbar-theme-menu"]],
  ["E7", ["s58-axis-matrix", "s58-axis-matrix-placement"]],
  ["E8", ["s66-inbox-audience-groups", "s70-inbox-row-anatomy", "s71-inbox-row-detail", "s84-operator-on-duty-proposal", "s90-coordinator-rename"]],
] as const;

function collect(point: string) {
  const result = spawnSync(process.execPath, [runner, point, "--list", "--workers=1"], {
    cwd: path.resolve(here, "../.."), encoding: "utf8", timeout: 30_000,
  });
  expect(result.error).toBeUndefined();
  expect(result.status, `${result.stdout}\n${result.stderr}`).toBe(0);
  const files = [...result.stdout.matchAll(/\[e2e\] › ([^:]+\.spec\.ts):\d+:\d+ ›/g)].map(match => match[1]);
  expect(files.length).toBeGreaterThan(0);
  return [...new Set(files)].sort();
}

it.each(points)("%s collects every named spec and no other files", (point, specs) => {
  expect(collect(point)).toEqual(specs.map(name => `${name}.spec.ts`).sort());
}, 30_000);

it("E9 collects the complete e2e project for the separate 95% judge", () => {
  const files = readdirSync(path.join(here, "tests"), { recursive: true })
    .filter((name): name is string => typeof name === "string" && name.endsWith(".spec.ts"))
    .map(name => name.split(path.sep).join("/"));
  expect(collect("E9")).toEqual(files.sort());
}, 30_000);

it("refuses a missing named spec instead of collecting only the remaining file", ({ onTestFinished }) => {
  const copy = mkdtempSync(path.join(os.tmpdir(), "bug937-coverage-"));
  onTestFinished(() => rmSync(copy, { recursive: true, force: true }));
  copyFileSync(runner, path.join(copy, "bug937-coverage.mjs"));
  mkdirSync(path.join(copy, "tests"));
  copyFileSync(path.join(here, "tests/s52-interaction-diagram.spec.ts"), path.join(copy, "tests/s52-interaction-diagram.spec.ts"));
  const result = spawnSync(process.execPath, [path.join(copy, "bug937-coverage.mjs"), "E1", "--list"], { encoding: "utf8" });
  expect(result.status).toBe(2);
  expect(result.stderr).toContain("E1: missing required spec files:");
  expect(result.stderr).toContain("s65-interaction-scenario-auto.spec.ts");
  expect(result.stderr).not.toContain("s52-interaction-diagram.spec.ts");
});

it.each(["--grep=one-test", "--project=demo", "--workers=0"])("refuses %s, which could narrow or change coverage", option => {
  const result = spawnSync(process.execPath, [runner, "E1", option], { encoding: "utf8" });
  expect(result.status).toBe(2);
  expect(result.stderr).toContain("Usage:");
});
