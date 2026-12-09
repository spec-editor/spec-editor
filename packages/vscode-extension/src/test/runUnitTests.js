/**
 * @implements COM-2021 -- run pinned-build verification without a desktop.
 * @implements REQ-010 -- use current test paths only.
 */
"use strict";
const path = require("node:path");
const { spawnSync } = require("node:child_process");

const PACKAGE_DIR = path.join(__dirname, "..", "..");

function run(command, args, options = {}) {
  const result = spawnSync(command, args, { stdio: "inherit", ...options });
  if (result.error) throw result.error;
  if (result.status !== 0) process.exit(result.status || 1);
}

/**
 * @implements COM-2021 -- a runner snapshot ships without node_modules, so
 * install the locked dev dependencies before the first require of them.
 * @implements COM-2026
 */
function ensureDependencies() {
  try {
    require.resolve("esbuild", { paths: [PACKAGE_DIR] });
    require.resolve("mocha/bin/mocha", { paths: [PACKAGE_DIR] });
  } catch {
    const npm = process.env.npm_execpath;
    if (npm) run(process.execPath, [npm, "ci"], { cwd: PACKAGE_DIR });
    else run(process.platform === "win32" ? "npm.cmd" : "npm", ["ci"], { cwd: PACKAGE_DIR, shell: process.platform === "win32" });
  }
}

(async () => {
  ensureDependencies();
  const { build } = require("esbuild");
  await Promise.all(["mcpJson", "liveUpdate", "webviewRuntime", "mcpHttp", "chatCapture"].map((name) => build({
    entryPoints: [`src/${name}.ts`], bundle: true, platform: "node", format: "cjs",
    target: "node16", outfile: `dist/${name}.test.js`,
  })));
  const args = process.argv.slice(2);
  run(process.execPath, [require.resolve("mocha/bin/mocha"),
    "src/test/liveUpdate.mocha.test.js", "src/test/staticCommands.mocha.test.js",
    "src/test/mcpJson.mocha.test.js", "src/test/editorPackages.mocha.test.js",
    "src/test/webviewRuntime.mocha.test.js", "src/test/mcpHttp.mocha.test.js",
    "src/test/ensureWebviewBundle.mocha.test.js", "src/test/selectVscodeBuild.mocha.test.js", "src/test/chatCapture.mocha.test.js", ...args]);
  // Forward focused selectors to Mocha. Desktop smoke remains available via
  // test-sections and test-sections-vsix, with its VS Code cache requirements.
  if (!args.length) {
    run(process.execPath, ["--test", "src/test/webviewSections.node.test.js", "src/test/diagramView.node.test.js"]);
  }
})().catch((error) => { console.error(error); process.exitCode = 1; });
