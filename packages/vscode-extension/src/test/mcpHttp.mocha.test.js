/** @implements COM-2080 */
"use strict";
const assert = require("node:assert/strict");
const { Duplex } = require("node:stream");
const { McpHttpClient } = require("../../dist/mcpHttp.test.js");

// Exercise Node's real HTTP request/response parsing and agent queue through
// an in-memory peer. No listener or running development server is needed.
function peer(client) {
  const pending = [];
  const calls = [];
  let active = 0, peak = 0;
  client.agent.createConnection = () => {
    active++;
    peak = Math.max(peak, active);
    let request = "", answered = false;
    return new class extends Duplex {
      _read() {}
      _write(chunk, _encoding, done) {
        request += chunk.toString("utf8");
        done();
        const split = request.indexOf("\r\n\r\n");
        if (split < 0 || answered) return;
        const length = Number(request.slice(0, split).match(/Content-Length: (\d+)/i)[1]);
        const body = request.slice(split + 4);
        if (Buffer.byteLength(body) < length) return;
        answered = true;
        calls.push(JSON.parse(body));
        pending.push((status = 200) => {
          const result = JSON.stringify({ result: { title: "Diagram é" } });
          this.push(`HTTP/1.1 ${status} Response\r\nContent-Length: ${Buffer.byteLength(result)}\r\nConnection: close\r\n\r\n${result}`);
          this.push(null);
        });
      }
      _destroy(error, done) { active--; done(error); }
      setTimeout() { return this; }
      setNoDelay() { return this; }
      setKeepAlive() { return this; }
    }();
  };
  return { pending, calls, peak: () => peak };
}

describe("settle_diagram_view HTTP bridge", () => {
  it("queues a burst of 80 reads without consuming the server's 64 connections", async () => {
    const client = new McpHttpClient();
    const server = peer(client);
    let completed = 0;
    try {
      const calls = Array.from({ length: 80 }, (_, id) => client.call(8088, "tools/call", {
        name: "read_element", arguments: { element_id: `COM-${id}` },
      }).then((result) => { completed++; return result; }));
      while (completed < calls.length) {
        await new Promise(setImmediate);
        server.pending.splice(0).forEach((answer) => answer());
      }
      const results = await Promise.all(calls);
      assert.equal(server.calls.length, 80);
      assert.ok(server.peak() <= 8, `too many simultaneous HTTP connections: ${server.peak()}`);
      assert.ok(results.every((result) => result.result.title === "Diagram é"));
      assert.equal(new Set(server.calls.map((call) => call.params.arguments.element_id)).size, 80);
    } finally { client.dispose(); }
  });

  it("reports an HTTP refusal with its status", async () => {
    const client = new McpHttpClient();
    const server = peer(client);
    try {
      const result = client.call(8088, "tools/list");
      const rejected = assert.rejects(result, /MCP HTTP 503/);
      await new Promise(setImmediate);
      server.pending[0](503);
      await rejected;
    } finally { client.dispose(); }
  });
});
