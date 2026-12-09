/** @implements COM-2097 */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { selectVscodeBuild } = require("./selectVscodeBuild");

describe("COM-2097", () => {
  let root;
  beforeEach(() => { root = fs.mkdtempSync(path.join(os.tmpdir(), "se-vsc-cache-")); });
  afterEach(() => fs.rmSync(root, { recursive: true, force: true }));

  it("select_vscode_build: resolves the shared cache build, never the installed application", () => {
    const exe = path.join(root, "vscode-darwin-arm64-1.99.0/Visual Studio Code.app/Contents/MacOS/Electron");
    fs.mkdirSync(path.dirname(exe), { recursive: true });
    fs.writeFileSync(exe, "");
    const picked = selectVscodeBuild({ env: { SPEC_EDITOR_VSCODE_CACHE: root }, platform: "darwin" });
    assert.equal(picked.executable, exe);
    assert.ok(!picked.executable.startsWith("/Applications/"));
    assert.equal(picked.skip, undefined);
  });

  it("select_vscode_build: skips with a reason when the cache has no build", () => {
    const picked = selectVscodeBuild({ env: { SPEC_EDITOR_VSCODE_CACHE: path.join(root, "missing") }, platform: "darwin" });
    assert.equal(picked.executable, undefined);
    assert.match(picked.skip, /no @vscode\/test-electron build in .*missing/);
  });
});
