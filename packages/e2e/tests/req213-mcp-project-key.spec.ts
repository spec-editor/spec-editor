import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { FIXTURE_PROJECT_KEY } from "../fixture-project.js";
import { mcpCallTool, openView, readPorts } from "./helpers.js";

for (const transport of ["fetch", "request", "page.request"] as const) {
/** @implements REQ-213 — require actual HTTP headers before forwarding to the fixture engine. */
test(`${transport} MCP reads, writes and deletes carry the fixture identity @req213 @mcp-write-delete`, async ({ request, page }) => {
  const { mcpPort, projectDir } = readPorts();
  const manifest = fs.readFileSync(path.join(projectDir, "project.yaml"), "utf8");
  expect(manifest).toMatch(new RegExp(`^key: ${FIXTURE_PROJECT_KEY}$`, "m"));
  const calls: Array<{ tool: string; key: string | string[] | undefined; projectPath: string | string[] | undefined }> = [];
  const proxy = http.createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", (chunk: Buffer) => chunks.push(chunk));
    req.on("end", () => {
      const body = Buffer.concat(chunks);
      const rpc = JSON.parse(body.toString());
      calls.push({ tool: rpc.params.name, key: req.headers["x-project-key"], projectPath: req.headers["x-project-path"] });
      // Require identity here even when the upstream engine allows keyless calls.
      if (req.headers["x-project-key"] !== FIXTURE_PROJECT_KEY || req.headers["x-project-path"] !== projectDir) {
        res.writeHead(403, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ error: { message: "fixture project identity is required" } }));
        return;
      }
      const upstream = http.request({
        hostname: "127.0.0.1", port: mcpPort, path: "/mcp", method: "POST", headers: req.headers,
      }, (reply) => {
        res.writeHead(reply.statusCode!, reply.headers);
        reply.pipe(res);
      });
      upstream.on("error", (error) => {
        res.writeHead(502);
        res.end(error.message);
      });
      upstream.end(body);
    });
  });
  await new Promise<void>((resolve, reject) => {
    proxy.once("error", reject);
    proxy.listen(0, "127.0.0.1", resolve);
  });
  const proxyPort = (proxy.address() as { port: number }).port;
  const id = "MOD-REQ213-E2E";
  const call = async (tool: string, args: Record<string, unknown>) => {
    let text: string;
    if (transport === "fetch") {
      text = await mcpCallTool(proxyPort, tool, args);
    } else {
      const client = transport === "request" ? request : page.request;
      const response = await client.post(`http://127.0.0.1:${proxyPort}/mcp`, {
        // Per-call headers must preserve the identity set by the request fixture.
        headers: { "Content-Type": "application/json" },
        data: { jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: tool, arguments: args } },
      });
      expect(response.ok()).toBe(true);
      const rpc = await response.json();
      expect(rpc.error).toBeUndefined();
      expect(rpc.result.isError).not.toBe(true);
      text = rpc.result.content[0].text;
    }
    const result = JSON.parse(text);
    expect(result.status, JSON.stringify(result)).not.toBe("error");
    return result;
  };
  try {
    // No identity in the arguments: even delete_element must get it from headers.
    await call("write_element", {
      intent: "create", id, aspect: "modules", element_type: "module",
      title: "REQ-213 fixture identity", derived_from: [],
    });
    const element = await call("read_element", { element_id: id });
    expect(JSON.stringify(element)).toContain("REQ-213 fixture identity");
    await call("write_element", { intent: "update", id, title: "REQ-213 updated" });
    await call("delete_element", { element_id: id, force: true });
    const list = await call("list_all_elements", {});
    expect(list.elements.some((element: { id: string }) => element.id === id)).toBe(false);
    expect(calls).toEqual(["write_element", "read_element", "write_element", "delete_element", "list_all_elements"].map((tool) => ({
      tool, key: FIXTURE_PROJECT_KEY, projectPath: projectDir,
    })));
  } finally {
    try {
      await mcpCallTool(mcpPort, "delete_element", { element_id: id, force: true });
    } finally {
      await new Promise<void>((resolve, reject) => proxy.close((error) => error ? reject(error) : resolve()));
    }
  }
});
}

/** @implements REQ-213 — page-initiated reads, writes and deletes carry the fixture identity. */
test("browser MCP reads, writes and deletes carry the fixture identity @req213 @mcp-write-delete", async ({ page }) => {
  const { mcpPort } = readPorts();
  const preflight = await page.request.fetch(`http://127.0.0.1:${mcpPort}/mcp`, {
    method: "OPTIONS",
    headers: { Origin: new URL(readPorts().baseUrl).origin, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type,x-project-key,x-project-path" },
  });
  expect(preflight.status()).toBe(204);
  const allowed = preflight.headers()["access-control-allow-headers"].toLowerCase().split(/,\s*/);
  expect(allowed).toEqual(expect.arrayContaining(["x-project-key", "x-project-path"]));
  // @implements REQ-213 — inspect the network headers, including context headers.
  const calls: Array<Promise<{ key: string | undefined; projectPath: string | undefined }>> = [];
  page.on("request", (request) => {
    if (request.method() !== "POST" || new URL(request.url()).pathname !== "/mcp") return;
    calls.push(request.allHeaders().then(headers => ({
      key: headers["x-project-key"], projectPath: headers["x-project-path"],
    })));
  });
  await openView(page, "diagram");
  expect(calls.length).toBeGreaterThan(0);

  const id = "MOD-REQ213-BROWSER";
  const call = async (name: string, args: Record<string, unknown>) => {
    const rpc = await page.evaluate(async ({ mcpPort, name, args }) => {
      const response = await fetch(`http://127.0.0.1:${mcpPort}/mcp`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name, arguments: args } }),
      });
      if (!response.ok) throw new Error(`MCP HTTP ${response.status} calling ${name}`);
      return response.json();
    }, { mcpPort, name, args });
    expect(rpc.error).toBeUndefined();
    expect(rpc.result.isError).not.toBe(true);
    const result = JSON.parse(rpc.result.content[0].text);
    expect(result.status, JSON.stringify(result)).not.toBe("error");
    return result;
  };
  try {
    // The browser context supplies identity even when fetch and tool arguments do not.
    await call("write_element", {
      intent: "create", id, aspect: "modules", element_type: "module",
      title: "REQ-213 browser identity", derived_from: [],
    });
    expect(JSON.stringify(await call("read_element", { element_id: id }))).toContain("REQ-213 browser identity");
    await call("write_element", { intent: "update", id, title: "REQ-213 browser updated" });
    await call("delete_element", { element_id: id, force: true });
    const list = await call("list_all_elements", {});
    expect(list.elements.some((element: { id: string }) => element.id === id)).toBe(false);
  } finally {
    await mcpCallTool(mcpPort, "delete_element", { element_id: id, force: true });
  }
  for (const call of await Promise.all(calls)) {
    expect(call).toEqual({ key: FIXTURE_PROJECT_KEY, projectPath: readPorts().projectDir });
  }
});
