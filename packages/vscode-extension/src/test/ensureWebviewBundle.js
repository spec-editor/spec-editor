/**
 * @implements COM-2098
 * Operation ensure_webview_bundle: before a VS Code spec opens the extension,
 * dist/out/index.html exists in the (verify) copy -- linked from a built tree
 * (SPEC_EDITOR_BUILT_TREE or the checkout this copy was made from), else built.
 */
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

const INDEX = path.join("dist", "out", "index.html");

function builtTrees(extension) {
  const repo = path.resolve(extension, "../..");
  return [process.env.SPEC_EDITOR_BUILT_TREE, process.env.SPEC_EDITOR_SOURCE_TREE, repo]
    .filter(Boolean)
    .map((root) => path.join(path.resolve(root), "packages", "vscode-extension"))
    .filter((dir) => dir !== extension);
}

function buildBundle(extension) {
  const result = spawnSync("npm", ["run", "build"], { cwd: extension, stdio: "inherit", timeout: 600_000 });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error(`npm run build exited ${result.status}`);
}

function ensureWebviewBundle(extension, { trees = builtTrees(extension), build = buildBundle } = {}) {
  const index = path.join(extension, INDEX);
  if (fs.existsSync(index)) return index;
  const out = path.join(extension, "dist", "out");
  for (const tree of trees) {
    if (!fs.existsSync(path.join(tree, INDEX))) continue;
    fs.mkdirSync(path.dirname(out), { recursive: true });
    fs.rmSync(out, { recursive: true, force: true });
    fs.symlinkSync(path.join(tree, "dist", "out"), out, "dir");
    if (fs.existsSync(index)) return index;
  }
  build(extension);
  if (!fs.existsSync(index)) throw new Error(`webview bundle missing after build: ${index}`);
  return index;
}

module.exports = { ensureWebviewBundle };
