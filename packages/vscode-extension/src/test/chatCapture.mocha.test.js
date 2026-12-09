/** @implements COM-2144 */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { resolveCaptureRoute, REGISTER_COMMAND } = require("../../dist/chatCapture.test.js");

describe("resolveCaptureRoute", () => {
  let home, a, b;
  beforeEach(() => {
    const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "se-route-")));
    home = path.join(root, "home");
    a = path.join(root, "a");
    b = path.join(root, "b");
    for (const dir of [home, a, b]) fs.mkdirSync(dir);
    fs.writeFileSync(path.join(home, "projects.json"), JSON.stringify({
      a: { path: a, ports: { mcp: 4101 } },
      b: { path: b, ports: { mcp: 4102 } },
    }));
  });

  it("picks the record of the window's folder, not the first or a fixed port", () => {
    assert.deepEqual(resolveCaptureRoute(b, { SPEC_EDITOR_HOME: home }), { key: "b", projectPath: b, port: 4102 });
  });

  it("returns null for an unregistered folder, a missing registry and a record without a port", () => {
    assert.equal(resolveCaptureRoute(os.tmpdir(), { SPEC_EDITOR_HOME: home }), null);
    assert.equal(resolveCaptureRoute(a, { SPEC_EDITOR_HOME: path.join(home, "none") }), null);
    fs.writeFileSync(path.join(home, "projects.json"), JSON.stringify({ a: { path: a } }));
    assert.equal(resolveCaptureRoute(a, { SPEC_EDITOR_HOME: home }), null);
  });

  it("names the registering command", () => assert.equal(REGISTER_COMMAND, "spec-editor init"));
});
