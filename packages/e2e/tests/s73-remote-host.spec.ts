import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { remotePorts } from "../stand.js";
import { readPorts } from "./helpers.js";

/**
 * S73 — e2e criteria against a remote host take SPEC_E2E_BASE_URL /
 * SPEC_E2E_MCP_URL from the host element's `base_url` / `mcp_url`;
 * stand.ts honours them instead of starting local servers and hands the
 * worker fixture the same ports structure a local stand has.
 *
 * @implements REQ-122
 */
const STUB_HOST = `---
address: deploy@stand.example.com
aspect: implementation
base_url: http://stand.example.com:3080
checkout_path: /srv/spec-editor
element_type: host
id: HOST-stand
kind: test
mcp_url: http://stand.example.com:8088
runner_roles:
- devops
- tester
---

Stub remote stand.
`;

function hostAttribute(file: string, name: string): string {
  const line = fs.readFileSync(file, "utf8").split("\n").find((l) => l.startsWith(`${name}: `));
  if (!line) throw new Error(`${file} has no ${name}`);
  return line.slice(name.length + 2).trim();
}

test("S73 @remote-host global-setup runs against the host element's URLs", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "remote-host-"));
  const hostFile = path.join(dir, "HOST-stand.md");
  fs.writeFileSync(hostFile, STUB_HOST);
  const env = {
    SPEC_E2E_BASE_URL: hostAttribute(hostFile, "base_url"),
    SPEC_E2E_MCP_URL: hostAttribute(hostFile, "mcp_url"),
  };

  const remote = remotePorts(env);
  expect(remote).toEqual({
    mcpPort: 8088,
    frontendPort: 3080,
    baseUrl: "http://stand.example.com:3080",
    mcpUrl: "http://stand.example.com:8088",
    remote: true,
  });
  // No local server was started for it: there is no PID to stop.
  expect(Object.keys(remote ?? {}).filter((k) => k.endsWith("Pid"))).toEqual([]);

  // Same structure as this (local) run's own ports.json.
  const local = readPorts();
  for (const key of ["mcpPort", "frontendPort", "baseUrl"] as const) {
    expect(typeof remote?.[key]).toBe(typeof local[key]);
  }

  // Without both variables the run starts its own servers.
  expect(remotePorts({})).toBeNull();
  expect(remotePorts({ SPEC_E2E_BASE_URL: env.SPEC_E2E_BASE_URL })).toBeNull();
  fs.rmSync(dir, { recursive: true, force: true });
});
