/** @implements COM-2098 */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { ensureWebviewBundle } = require("./ensureWebviewBundle");

describe("COM-2098", () => {
  let root;
  beforeEach(() => { root = fs.mkdtempSync(path.join(os.tmpdir(), "se-bundle-")); });
  afterEach(() => fs.rmSync(root, { recursive: true, force: true }));

  const extensionIn = (base) => {
    const dir = path.join(base, "packages", "vscode-extension");
    fs.mkdirSync(path.join(dir, "dist"), { recursive: true });
    fs.writeFileSync(path.join(dir, "dist", "extension.js"), "");
    return dir;
  };

  it("ensure_webview_bundle: links index.html from a built tree", () => {
    const built = extensionIn(path.join(root, "built"));
    fs.mkdirSync(path.join(built, "dist", "out"));
    fs.writeFileSync(path.join(built, "dist", "out", "index.html"), "<html></html>");
    const copy = extensionIn(path.join(root, "copy"));
    const index = ensureWebviewBundle(copy, { trees: [built], build: () => assert.fail("must not build") });
    assert.ok(fs.existsSync(index));
    assert.equal(fs.readFileSync(index, "utf8"), "<html></html>");
  });

  it("ensure_webview_bundle: builds when no built tree exists", () => {
    const copy = extensionIn(path.join(root, "copy"));
    const index = ensureWebviewBundle(copy, {
      trees: [],
      build: (dir) => {
        fs.mkdirSync(path.join(dir, "dist", "out"));
        fs.writeFileSync(path.join(dir, "dist", "out", "index.html"), "x");
      },
    });
    assert.ok(fs.existsSync(index));
  });
});
