// @implements COM-3163
// @implements COM-3194
// Unit tests for @spec-editor/trace-sdk (TypeScript/JavaScript runtime tracing SDK).

import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import http from "node:http";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { describe, it } from "node:test";
import {
  Tracer,
  normalizeIngestUrl,
  parseTraceLevelsPayload,
  readReceiverDescriptor,
  resolveEndpoint,
  resolveTraceLevelsUrl,
} from "../src/index.ts";
import type { RuntimeTraceEvent } from "../src/index.ts";

interface ReceivedHttpBatch {
  url: string;
  headers: http.IncomingHttpHeaders;
  body: string;
  json?: {
    request_id?: string;
    events?: RuntimeTraceEvent[];
    operations?: RuntimeTraceEvent[];
  };
}

function startHttpIngestServer(): Promise<{
  url: string;
  batches: ReceivedHttpBatch[];
  close: () => Promise<void>;
}> {
  const batches: ReceivedHttpBatch[] = [];
  const server = http.createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", (chunk: Buffer) => chunks.push(chunk));
    req.on("end", () => {
      const body = Buffer.concat(chunks).toString("utf8");
      const entry: ReceivedHttpBatch = {
        url: req.url ?? "",
        headers: req.headers,
        body,
      };
      if ((req.headers["content-type"] ?? "").includes("application/json")) {
        entry.json = JSON.parse(body);
      }
      batches.push(entry);
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: true }));
    });
  });

  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address() as net.AddressInfo;
      resolve({
        url: `http://127.0.0.1:${addr.port}`,
        batches,
        close: () =>
          new Promise<void>((resClose) => {
            server.close(() => resClose());
          }),
      });
    });
  });
}

interface ReceivedTcpRequest {
  token: string;
  request_id: string;
  operations: RuntimeTraceEvent[];
}

function startTcpReceiverServer(expectedToken: string): Promise<{
  address: string;
  requests: ReceivedTcpRequest[];
  close: () => Promise<void>;
}> {
  const requests: ReceivedTcpRequest[] = [];
  const server = net.createServer((socket) => {
    let buffer = Buffer.alloc(0);
    socket.on("data", (chunk: Buffer) => {
      buffer = Buffer.concat([buffer, chunk]);
      while (buffer.byteLength >= 4) {
        const frameLen = buffer.readUInt32BE(0);
        if (buffer.byteLength < 4 + frameLen) {
          break;
        }
        const payload = buffer.subarray(4, 4 + frameLen).toString("utf8");
        buffer = buffer.subarray(4 + frameLen);
        const parsed = JSON.parse(payload) as ReceivedTcpRequest;
        requests.push(parsed);
        const ack =
          parsed.token === expectedToken
            ? { Ok: { value: parsed.operations, queue_ms: 0.1, transaction_ms: 0.2 } }
            : { Err: "receiver authentication refused" };
        const ackBytes = Buffer.from(JSON.stringify(ack), "utf8");
        const header = Buffer.alloc(4);
        header.writeUInt32BE(ackBytes.byteLength, 0);
        socket.write(Buffer.concat([header, ackBytes]));
      }
    });
  });

  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address() as net.AddressInfo;
      resolve({
        address: `127.0.0.1:${addr.port}`,
        requests,
        close: () =>
          new Promise<void>((resClose) => {
            server.close(() => resClose());
          }),
      });
    });
  });
}

describe("@spec-editor/trace-sdk (COM-3163)", () => {
  it("falls back to zero-overhead no-op when unattached", async () => {
    const prevUrl = process.env.SPEC_EDITOR_RECEIVER_URL;
    const prevProject = process.env.SPEC_EDITOR_PROJECT;
    delete process.env.SPEC_EDITOR_RECEIVER_URL;
    delete process.env.SPEC_EDITOR_PROJECT;
    try {
      const tracer = new Tracer({ flushIntervalMs: 0, disableExitHooks: true });
      assert.equal(tracer.isAttached(), false);

      const add = tracer.implementsElement("COM-3163", (a: number, b: number) => a + b);
      assert.equal(add(2, 3), 5);

      const fail = tracer.implementsElement("COM-3163", () => {
        throw new Error("boom");
      });
      assert.throws(() => fail(), /boom/);

      assert.equal(tracer.bufferedCount(), 0);
      assert.equal(tracer.getStats().enqueued, 0);
      await tracer.shutdown();
    } finally {
      if (prevUrl !== undefined) process.env.SPEC_EDITOR_RECEIVER_URL = prevUrl;
      if (prevProject !== undefined) process.env.SPEC_EDITOR_PROJECT = prevProject;
    }
  });

  it("emits canonical events over HTTP ingest with nested async span propagation", async () => {
    const srv = await startHttpIngestServer();
    try {
      const tracer = new Tracer({
        receiverUrl: srv.url,
        token: "test-token",
        host: "unit-host",
        flushIntervalMs: 0,
        disableExitHooks: true,
      });

      const inner = tracer.implementsElement(
        "COM-3163",
        async (x: number) => {
          await new Promise((r) => setTimeout(r, 5));
          return x * 2;
        },
        { operation: "inner_work", payload: { step: "inner" } },
      );

      const outer = tracer.implementsElement(
        "COM-3163",
        async (x: number) => {
          return await inner(x + 1);
        },
        { operation: "outer_work" },
      );

      const value = await outer(4);
      assert.equal(value, 10);
      await tracer.shutdown();

      assert.equal(srv.batches.length, 1);
      const batch = srv.batches[0];
      assert.equal(batch.url, "/api/traces/ingest");
      assert.equal(batch.headers.authorization, "Bearer test-token");
      assert.ok(batch.json?.request_id);
      const events = batch.json?.events ?? [];
      assert.equal(events.length, 2);

      const [innerEv, outerEv] = events;
      assert.equal(innerEv.element_id, "COM-3163");
      assert.equal(innerEv.operation, "inner_work");
      assert.equal(innerEv.event, "op/finished");
      assert.equal(innerEv.outcome, "ok");
      assert.equal(innerEv.level, "info");
      assert.equal(innerEv.host, "unit-host");
      assert.equal(innerEv.payload.step, "inner");
      assert.ok(typeof innerEv.duration_ms === "number" && innerEv.duration_ms >= 0);

      assert.equal(outerEv.operation, "outer_work");
      assert.equal(outerEv.parent_span_id, null);
      assert.equal(innerEv.run_id, outerEv.run_id);
      assert.equal(innerEv.parent_span_id, outerEv.span_id);
    } finally {
      await srv.close();
    }
  });

  it("supports Stage 3 and legacy decorators plus error outcomes and implementsModule", async () => {
    const srv = await startHttpIngestServer();
    try {
      const tracer = new Tracer({
        receiverUrl: `${srv.url}/custom/ingest`,
        flushIntervalMs: 0,
        disableExitHooks: true,
      });

      tracer.implementsModule("COM-3163");
      assert.deepEqual(tracer.getRegisteredModules(), ["COM-3163"]);

      // Stage 3 decorator form: (method, { kind: "method", name })
      const stage3Decorator = tracer.implementsDecorator("COM-3163");
      const stage3Method = stage3Decorator(
        function compute(n: number) {
          return n + 10;
        },
        { kind: "method", name: "compute" },
      ) as (n: number) => number;
      assert.equal(stage3Method(5), 15);

      // Legacy TypeScript decorator form: (target, propertyKey, descriptor)
      const legacyDesc: PropertyDescriptor = {
        value() {
          throw new TypeError("bad input");
        },
      };
      tracer.implementsDecorator("COM-3163")({}, "failOp", legacyDesc);
      assert.throws(() => legacyDesc.value(), /bad input/);

      await tracer.shutdown();

      assert.equal(srv.batches.length, 1);
      assert.equal(srv.batches[0].url, "/custom/ingest");
      const events = srv.batches[0].json?.events ?? [];
      assert.equal(events.length, 2);

      assert.equal(events[0].operation, "compute");
      assert.equal(events[0].event, "op/finished");
      assert.equal(events[0].outcome, "ok");

      assert.equal(events[1].operation, "failOp");
      assert.equal(events[1].event, "op/failed");
      assert.equal(events[1].outcome, "error");
      assert.equal(events[1].level, "error");
      assert.equal(events[1].payload.error_type, "TypeError");
      assert.equal(events[1].payload.error, "bad input");
    } finally {
      await srv.close();
    }
  });

  it("discovers receiver.json and delivers length-prefixed TCP frames", async () => {
    const token = "a".repeat(64);
    const tcpSrv = await startTcpReceiverServer(token);
    const tmpProject = mkdtempSync(path.join(os.tmpdir(), "se-sdk-ts-"));
    try {
      const tsDir = path.join(tmpProject, "runtime", "tracestorage");
      mkdirSync(tsDir, { recursive: true });
      writeFileSync(
        path.join(tsDir, "receiver.json"),
        JSON.stringify({
          version: 1,
          project: tmpProject,
          state: "ready",
          mode: "receiver",
          address: tcpSrv.address,
          token,
        }),
        { mode: 0o600 },
      );

      const desc = readReceiverDescriptor(tmpProject);
      assert.ok(desc);
      assert.equal(desc.address, tcpSrv.address);

      const resolved = resolveEndpoint(undefined, tmpProject);
      assert.ok(resolved && resolved.kind === "tcp");

      const tracer = new Tracer({
        projectDir: tmpProject,
        flushIntervalMs: 0,
        disableExitHooks: true,
      });

      const work = tracer.implementsElement("COM-3163", () => "done", {
        operation: "tcp_emit",
      });
      assert.equal(work(), "done");
      await tracer.shutdown();

      assert.equal(tcpSrv.requests.length, 1);
      assert.equal(tcpSrv.requests[0].token, token);
      assert.ok(tcpSrv.requests[0].request_id.length > 0);
      assert.equal(tcpSrv.requests[0].operations.length, 1);
      assert.equal(tcpSrv.requests[0].operations[0].operation, "tcp_emit");
      assert.equal(tcpSrv.requests[0].operations[0].element_id, "COM-3163");
    } finally {
      await tcpSrv.close();
      rmSync(tmpProject, { recursive: true, force: true });
    }
  });

  it("enforces bounded ring buffer capacity and trace level filtering", async () => {
    const srv = await startHttpIngestServer();
    try {
      const tracer = new Tracer({
        receiverUrl: srv.url,
        bufferCapacity: 3,
        batchSize: 10,
        flushIntervalMs: 0,
        disableExitHooks: true,
      });

      // Off level suppresses all events for COM-OFF
      tracer.setTraceLevel("COM-OFF", "off");
      tracer.traceSpan("COM-OFF", "ignored", () => 1);
      assert.equal(tracer.bufferedCount(), 0);
      assert.equal(tracer.getStats().suppressed, 1);

      // Debug level emits both op/started and op/finished
      tracer.setTraceLevel("COM-DBG", "debug");
      tracer.traceSpan("COM-DBG", "verbose_op", () => 42);
      assert.equal(tracer.bufferedCount(), 2);

      // Overflow ring buffer of size 3: push 3 more events -> 2 dropped
      tracer.emit("COM-3163", "ev1", "log", "info");
      tracer.emit("COM-3163", "ev2", "log", "info");
      tracer.emit("COM-3163", "ev3", "log", "info");
      assert.equal(tracer.bufferedCount(), 3);
      assert.equal(tracer.getStats().dropped, 2);

      await tracer.shutdown();
      assert.equal(srv.batches.length, 1);
      const ops = (srv.batches[0].json?.events ?? []).map((e) => e.operation);
      assert.deepEqual(ops, ["ev1", "ev2", "ev3"]);
    } finally {
      await srv.close();
    }
  });

  it("supports NDJSON format and swallows unreachable receiver errors without throwing", async () => {
    const srv = await startHttpIngestServer();
    try {
      const tracer = new Tracer({
        receiverUrl: srv.url,
        httpFormat: "ndjson",
        flushIntervalMs: 0,
        disableExitHooks: true,
      });
      tracer.emit("COM-3163", "nd1", "op/finished", "info", { outcome: "ok", durationMs: 1.5 });
      tracer.emit("COM-3163", "nd2", "op/finished", "info", { outcome: "ok", durationMs: 2.5 });
      await tracer.shutdown();

      assert.equal(srv.batches.length, 1);
      assert.equal(srv.batches[0].headers["content-type"], "application/x-ndjson");
      const lines = srv.batches[0].body.trim().split("\n");
      assert.equal(lines.length, 2);
      assert.equal((JSON.parse(lines[0]) as RuntimeTraceEvent).operation, "nd1");
      assert.equal((JSON.parse(lines[1]) as RuntimeTraceEvent).operation, "nd2");
    } finally {
      await srv.close();
    }

    // Unreachable receiver must never crash host app
    const brokenTracer = new Tracer({
      receiverUrl: "http://127.0.0.1:1/api/traces/ingest",
      timeoutMs: 200,
      flushIntervalMs: 0,
      disableExitHooks: true,
    });
    const res = brokenTracer.traceSpan("COM-3163", "safe_op", () => "still-works");
    assert.equal(res, "still-works");
    await brokenTracer.shutdown();
    assert.equal(brokenTracer.getStats().transportErrors, 1);
    assert.equal(normalizeIngestUrl("http://127.0.0.1:8765"), "http://127.0.0.1:8765/api/traces/ingest");
  });
});

describe("@spec-editor/trace-sdk trace level sync (COM-3194)", () => {
  function startTraceLevelsServer(
    getPayload: (req: http.IncomingMessage) => { status?: number; body: unknown },
  ): Promise<{
    url: string;
    levelRequests: Array<{ url: string; headers: http.IncomingHttpHeaders }>;
    ingestBatches: ReceivedHttpBatch[];
    close: () => Promise<void>;
  }> {
    const levelRequests: Array<{ url: string; headers: http.IncomingHttpHeaders }> = [];
    const ingestBatches: ReceivedHttpBatch[] = [];
    const server = http.createServer((req, res) => {
      const reqUrl = req.url ?? "";
      if (req.method === "GET" && reqUrl.startsWith("/api/traces/levels")) {
        levelRequests.push({ url: reqUrl, headers: req.headers });
        const reply = getPayload(req);
        res.writeHead(reply.status ?? 200, { "Content-Type": "application/json" });
        res.end(JSON.stringify(reply.body));
        return;
      }
      const chunks: Buffer[] = [];
      req.on("data", (chunk: Buffer) => chunks.push(chunk));
      req.on("end", () => {
        const body = Buffer.concat(chunks).toString("utf8");
        const entry: ReceivedHttpBatch = {
          url: reqUrl,
          headers: req.headers,
          body,
        };
        if ((req.headers["content-type"] ?? "").includes("application/json")) {
          entry.json = JSON.parse(body);
        }
        ingestBatches.push(entry);
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ ok: true }));
      });
    });

    return new Promise((resolve) => {
      server.listen(0, "127.0.0.1", () => {
        const addr = server.address() as net.AddressInfo;
        resolve({
          url: `http://127.0.0.1:${addr.port}`,
          levelRequests,
          ingestBatches,
          close: () =>
            new Promise<void>((resClose) => {
              server.close(() => resClose());
            }),
        });
      });
    });
  }

  it("syncs observation_config overrides from se-server and caches locally without per-call round-trips", async () => {
    let payload: unknown = [
      {
        element: "COM-3194",
        host: "sdk-host",
        level: "debug",
        flag: true,
        ttl_expires_ms: Date.now() + 60_000,
      },
      {
        element: "COM-TRACE",
        host: "sdk-host",
        level: "trace",
        flag: true,
        ttl_expires_ms: Date.now() + 60_000,
      },
      {
        element: "COM-OTHER-HOST",
        host: "other-host",
        level: "debug",
        flag: true,
        ttl_expires_ms: Date.now() + 60_000,
      },
      {
        element: "COM-EXPIRED",
        host: "sdk-host",
        level: "debug",
        flag: true,
        ttl_expires_ms: Date.now() - 1000,
      },
    ];

    const srv = await startTraceLevelsServer(() => ({ body: payload }));
    try {
      const tracer = new Tracer({
        receiverUrl: srv.url,
        token: "sync-token",
        host: "sdk-host",
        defaultLevel: "info",
        levelCacheTtlMs: 2000,
        flushIntervalMs: 0,
        disableExitHooks: true,
      });

      const synced = await tracer.syncTraceLevels();
      assert.equal(synced, true);
      assert.equal(srv.levelRequests.length, 1);
      assert.equal(srv.levelRequests[0].url, "/api/traces/levels?host=sdk-host");
      assert.equal(srv.levelRequests[0].headers.authorization, "Bearer sync-token");

      // Repeated lookups and spans reuse the local cache without extra HTTP calls.
      assert.equal(tracer.getTraceLevel("COM-3194"), "debug");
      assert.equal(tracer.getTraceLevel("COM-TRACE"), "debug");
      assert.equal(tracer.getTraceLevel("COM-OTHER-HOST"), "info");
      assert.equal(tracer.getTraceLevel("COM-EXPIRED"), "info");
      assert.equal(tracer.getTraceLevel("COM-UNSET"), "info");

      const cachedAgain = await tracer.syncTraceLevels();
      assert.equal(cachedAgain, true);
      assert.equal(srv.levelRequests.length, 1);

      // Debug override emits both op/started and op/finished.
      tracer.traceSpan("COM-3194", "synced_debug_op", () => "ok");
      assert.equal(tracer.bufferedCount(), 2);

      // Live update on se-server replaces cached override when forced or after TTL.
      payload = { levels: { "COM-3194": "off" } };
      assert.equal(await tracer.syncTraceLevels(true), true);
      assert.equal(srv.levelRequests.length, 2);
      assert.equal(tracer.getTraceLevel("COM-3194"), "off");
      assert.equal(tracer.getTraceLevel("COM-TRACE"), "info");

      tracer.traceSpan("COM-3194", "suppressed_after_update", () => "ok");
      assert.equal(tracer.bufferedCount(), 2);

      await tracer.shutdown();
      assert.equal(srv.ingestBatches.length, 1);
      assert.equal(srv.ingestBatches[0].json?.events?.length, 2);
    } finally {
      await srv.close();
    }
  });

  it("refreshes remote overrides after short local cache TTL and respects per-entry expiry", async () => {
    let serverLevel = "debug";
    const srv = await startTraceLevelsServer(() => ({
      body: {
        levels: [
          {
            element: "COM-TTL",
            host: "ttl-host",
            level: serverLevel,
            ttl_expires_ms: Date.now() + 60_000,
          },
          {
            element: "COM-SHORT",
            host: "ttl-host",
            level: "debug",
            ttl_expires_ms: Date.now() + 30,
          },
        ],
      },
    }));

    try {
      const tracer = new Tracer({
        receiverUrl: srv.url,
        host: "ttl-host",
        defaultLevel: "info",
        levelCacheTtlMs: 50,
        levelSyncIntervalMs: 0,
        flushIntervalMs: 0,
        disableExitHooks: true,
      });

      assert.equal(await tracer.syncTraceLevels(), true);
      assert.equal(tracer.getTraceLevel("COM-TTL"), "debug");
      assert.equal(tracer.getTraceLevel("COM-SHORT"), "debug");
      assert.equal(srv.levelRequests.length, 1);

      // Wait for local cache TTL and per-entry expiry to pass.
      serverLevel = "warn";
      await new Promise((r) => setTimeout(r, 70));

      // Expired cache entries fall back to default until next sync.
      assert.equal(tracer.getTraceLevel("COM-SHORT"), "info");

      // Next sync fetches fresh override without needing force=true.
      assert.equal(await tracer.syncTraceLevels(), true);
      assert.equal(srv.levelRequests.length, 2);
      assert.equal(tracer.getTraceLevel("COM-TTL"), "warn");

      await tracer.shutdown();
    } finally {
      await srv.close();
    }
  });

  it("never blocks when unattached and preserves still-valid cache on transient se-server errors", async () => {
    const prevUrl = process.env.SPEC_EDITOR_RECEIVER_URL;
    const prevProject = process.env.SPEC_EDITOR_PROJECT;
    const prevLevels = process.env.SPEC_EDITOR_TRACE_LEVELS_URL;
    delete process.env.SPEC_EDITOR_RECEIVER_URL;
    delete process.env.SPEC_EDITOR_PROJECT;
    delete process.env.SPEC_EDITOR_TRACE_LEVELS_URL;
    try {
      const unattached = new Tracer({
        flushIntervalMs: 0,
        disableExitHooks: true,
      });
      assert.equal(await unattached.syncTraceLevels(), false);
      assert.equal(unattached.getTraceLevel("COM-3194"), "info");
      await unattached.shutdown();
    } finally {
      if (prevUrl !== undefined) process.env.SPEC_EDITOR_RECEIVER_URL = prevUrl;
      if (prevProject !== undefined) process.env.SPEC_EDITOR_PROJECT = prevProject;
      if (prevLevels !== undefined) process.env.SPEC_EDITOR_TRACE_LEVELS_URL = prevLevels;
    }

    let failServer = false;
    const srv = await startTraceLevelsServer(() =>
      failServer
        ? { status: 503, body: { error: "unavailable" } }
        : { body: { levels: { "COM-3194": "debug" } } },
    );

    try {
      const tracer = new Tracer({
        receiverUrl: srv.url,
        host: "resilient-host",
        levelCacheTtlMs: 2000,
        flushIntervalMs: 0,
        disableExitHooks: true,
      });

      assert.equal(await tracer.syncTraceLevels(), true);
      assert.equal(tracer.getTraceLevel("COM-3194"), "debug");

      // Transient server error returns false and keeps the still-unexpired cached level.
      failServer = true;
      assert.equal(await tracer.syncTraceLevels(true), false);
      assert.equal(tracer.getTraceLevel("COM-3194"), "debug");

      await tracer.shutdown();
    } finally {
      await srv.close();
    }
  });

  it("derives trace levels URL from receiver.json ingest_url and parses map/array payloads", async () => {
    const srv = await startTraceLevelsServer(() => ({
      body: {
        overrides: [
          { element_id: "COM-3194", level: "error" },
        ],
      },
    }));
    const tmpProject = mkdtempSync(path.join(os.tmpdir(), "se-sdk-ts-levels-"));
    try {
      const tsDir = path.join(tmpProject, "runtime", "tracestorage");
      mkdirSync(tsDir, { recursive: true });
      writeFileSync(
        path.join(tsDir, "receiver.json"),
        JSON.stringify({
          version: 1,
          project: tmpProject,
          state: "ready",
          mode: "receiver",
          ingest_url: `${srv.url}/api/traces/ingest`,
          token: "b".repeat(64),
        }),
        { mode: 0o600 },
      );

      const resolved = resolveEndpoint(undefined, tmpProject);
      assert.ok(resolved && resolved.kind === "http");
      assert.equal(
        resolveTraceLevelsUrl(resolved, "dev-box"),
        `${srv.url}/api/traces/levels?host=dev-box`,
      );

      const tracer = new Tracer({
        projectDir: tmpProject,
        host: "dev-box",
        flushIntervalMs: 0,
        disableExitHooks: true,
      });

      assert.equal(await tracer.syncTraceLevels(), true);
      assert.equal(tracer.getTraceLevel("COM-3194"), "error");
      await tracer.shutdown();

      const parsed = parseTraceLevelsPayload({ "COM-1": "warn", "COM-2": "trace" });
      assert.deepEqual(parsed, [
        { elementId: "COM-1", level: "warn" },
        { elementId: "COM-2", level: "debug" },
      ]);
    } finally {
      await srv.close();
      rmSync(tmpProject, { recursive: true, force: true });
    }
  });
});
