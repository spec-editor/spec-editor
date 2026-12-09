/** @implements COM-1000, COM-1001, COM-1321 */
// Unit tests for _ensureMcpJson (src/mcpJson.ts): delegation to `spec-editor mcp install`.
"use strict";
const assert = require("assert").strict;
const { ensureMcpJson } = require("../../dist/mcpJson.test.js");

function fake(out) {
  const calls = [];
  return {
    calls,
    deps: { run: (command, args) => { calls.push({ command, args }); return out; } },
  };
}

it("_ensureMcpJson delegates to mcp install for the claude-code client", () => {
  const f = fake("claude-code: written (/ws/.mcp.json)\n");
  assert.equal(ensureMcpJson("/ws", "spec-editor", f.deps), "/ws/.mcp.json");
  assert.deepEqual(f.calls, [
    { command: "spec-editor", args: ["mcp", "install", "--client", "claude-code", "-p", "/ws"] },
  ]);
});

it("_ensureMcpJson reports dry-run output path", () => {
  const f = fake("claude-code: would write (/ws/.mcp.json)\n");
  assert.equal(ensureMcpJson("/ws", "spec-editor", f.deps), "/ws/.mcp.json");
});

it("_ensureMcpJson returns undefined when nothing changed", () => {
  const f = fake("claude-code: unchanged (/ws/.mcp.json)\n");
  assert.equal(ensureMcpJson("/ws", "spec-editor", f.deps), undefined);
});

it("_ensureMcpJson propagates failures of the command", () => {
  const deps = { run: () => { throw new Error("boom"); } };
  assert.throws(() => ensureMcpJson("/ws", "spec-editor", deps), /boom/);
});
