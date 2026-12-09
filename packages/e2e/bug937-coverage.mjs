#!/usr/bin/env node
/** SRC-BUG-937: each criterion runs exactly the operator's named spec files. */
import { spawnSync } from "node:child_process";
import { statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const specs = {
  E1: ["s52-interaction-diagram", "s65-interaction-scenario-auto"],
  E2: ["s31-main-screen", "run-axis-switcher", "run-dynamic", "run-image-lifecycle-single-tablist", "s25-element-view-axis-screenshots"],
  E3: ["s01-trace-map", "s53-aspect-views", "atlas-e2e-migration", "run-image-trace", "s89-register-view-replace"],
  E4: ["run-text-log"],
  E5: ["s33-aspect-overview", "s43-aspect-overview-drawn", "s53-aspect-views"],
  E6: ["atlas-host-toolbar-theme-menu"],
  E7: ["s58-axis-matrix", "s58-axis-matrix-placement"],
  E8: ["s66-inbox-audience-groups", "s70-inbox-row-anatomy", "s71-inbox-row-detail", "s84-operator-on-duty-proposal", "s90-coordinator-rename"],
  E9: [], // The release percentage is measured over the complete e2e project.
};
const [point, ...options] = process.argv.slice(2);
if (!Object.hasOwn(specs, point ?? "") || options.some(option => option !== "--list" && !/^--workers=[1-9]\d*$/.test(option))) {
  console.error("Usage: npm run test:bug937 -- E1|E2|E3|E4|E5|E6|E7|E8|E9 [--list] [--workers=N]");
  process.exit(2);
}
const here = fileURLToPath(new URL(".", import.meta.url));
const files = specs[point].map(name => path.join(here, "tests", `${name}.spec.ts`));
// Playwright succeeds if any selector matches. Refuse a partial file set before
// starting it, so removing one named spec cannot leave a green criterion.
const missing = files.filter(file => {
  try { return !statSync(file).isFile(); } catch { return true; }
});
if (missing.length) {
  console.error(`${point}: missing required spec files:\n${missing.join("\n")}`);
  process.exit(2);
}
const result = spawnSync("./run.sh", [
  "--no-report",
  ...files.map(file => `^${file.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}$`),
  ...options,
], { cwd: here, stdio: "inherit" });
if (result.error) console.error(result.error.message);
process.exit(result.status ?? 1);
