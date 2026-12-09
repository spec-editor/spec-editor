// Unit tests for src/proLoader.ts — the delivery plugin loader, no VS Code.
//
// proLoader.ts takes its filesystem/require access through injected
// `deps`, so every case here uses a fake module object instead of a real
// file on disk — exactly like opsTree.ts/blobDocuments.ts, it can be
// bundled standalone with esbuild and exercised with plain `node --test`
// (no Extension Host needed). The `test-unit` npm script bundles
// src/proLoader.ts to dist/proLoader.test.js before running this file.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { loadProModule, satisfiesMinVersion } = require("../../dist/proLoader.test.js");

const FAKE_PATH = "/fake/spec-editor-reviews-vscode.js";

function depsFor(moduleValue, existsSync = () => true) {
  return {
    existsSync,
    requireFn: (p) => {
      assert.equal(p, FAKE_PATH);
      if (moduleValue instanceof Error) throw moduleValue;
      return moduleValue;
    },
  };
}

// ── satisfiesMinVersion ──────────────────────────────────────────────

test("satisfiesMinVersion: current >= requirement is satisfied", () => {
  assert.equal(satisfiesMinVersion("1.4.0", ">=1.4.0"), true);
  assert.equal(satisfiesMinVersion("1.5.0", ">=1.4.0"), true);
  assert.equal(satisfiesMinVersion("2.0.0", ">=1.4.0"), true);
});

test("satisfiesMinVersion: current < requirement is not satisfied", () => {
  assert.equal(satisfiesMinVersion("1.3.9", ">=1.4.0"), false);
  assert.equal(satisfiesMinVersion("0.9.0", ">=1.4.0"), false);
});

test("satisfiesMinVersion: an unparseable requirement or current version never blocks loading", () => {
  assert.equal(satisfiesMinVersion("1.0.0", "whatever"), true);
  assert.equal(satisfiesMinVersion("not-a-version", ">=1.4.0"), true);
});

// ── loadProModule: happy path ────────────────────────────────────────

test("loadProModule: loads and activates a well-formed module", () => {
  const api = { marker: "the-api" };
  let receivedApi;
  const fakeModule = {
    activate(a) {
      receivedApi = a;
      return { dispose() {} };
    },
    requiresCore: ">=1.0.0",
  };
  const result = loadProModule(FAKE_PATH, api, "1.4.0", depsFor(fakeModule));
  assert.equal(result.ok, true);
  assert.equal(receivedApi, api);
  assert.equal(typeof result.contribution.dispose, "function");
});

test("loadProModule: a module with no requiresCore always loads", () => {
  const fakeModule = { activate: () => ({}) };
  const result = loadProModule(FAKE_PATH, {}, "0.0.1", depsFor(fakeModule));
  assert.equal(result.ok, true);
});

// ── loadProModule: failure paths (each must produce {ok:false}, never throw) ──

test("loadProModule: missing file on disk → not-found reason, require never called", () => {
  let requireCalled = false;
  const deps = {
    existsSync: () => false,
    requireFn: () => {
      requireCalled = true;
      return {};
    },
  };
  const result = loadProModule(FAKE_PATH, {}, "1.4.0", deps);
  assert.equal(result.ok, false);
  assert.match(result.reason, /not found on disk/);
  assert.equal(requireCalled, false);
});

test("loadProModule: require() throwing → load-failure reason, no throw", () => {
  const deps = depsFor(new Error("Cannot find module"));
  const result = loadProModule(FAKE_PATH, {}, "1.4.0", deps);
  assert.equal(result.ok, false);
  assert.match(result.reason, /failed to load/);
  assert.match(result.reason, /Cannot find module/);
});

test("loadProModule: a module with no activate() export → shape-mismatch reason", () => {
  const result = loadProModule(FAKE_PATH, {}, "1.4.0", depsFor({ notActivate: () => {} }));
  assert.equal(result.ok, false);
  assert.match(result.reason, /no activate\(api\) export/);
});

test("loadProModule: requiresCore unmet by the current core version → version reason, activate() never called", () => {
  let activateCalled = false;
  const fakeModule = {
    activate: () => {
      activateCalled = true;
    },
    requiresCore: ">=2.0.0",
  };
  const result = loadProModule(FAKE_PATH, {}, "1.4.0", depsFor(fakeModule));
  assert.equal(result.ok, false);
  assert.match(result.reason, /requires core >=2.0.0/);
  assert.match(result.reason, /current core is 1.4.0/);
  assert.equal(activateCalled, false);
});

test("loadProModule: activate() throwing → activate-failure reason, no throw", () => {
  const fakeModule = {
    activate: () => {
      throw new Error("boom during activation");
    },
  };
  const result = loadProModule(FAKE_PATH, {}, "1.4.0", depsFor(fakeModule));
  assert.equal(result.ok, false);
  assert.match(result.reason, /activate\(\) threw/);
  assert.match(result.reason, /boom during activation/);
});
