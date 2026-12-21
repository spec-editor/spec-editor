// @implements COM-3163
// @implements COM-3163.emit_multilang_runtime_trace
// @implements COM-3194
// @implements COM-3194.sync_ts_go_trace_levels
// Transport layer: receiver.json discovery, HTTP trace ingest, trace level sync, and loopback framed TCP.

import { randomUUID } from "node:crypto";
import { lstatSync, readFileSync } from "node:fs";
import http from "node:http";
import https from "node:https";
import net from "node:net";
import path from "node:path";
import type {
  ReceiverDescriptor,
  RemoteTraceLevelOverride,
  RuntimeTraceEvent,
  TraceLevel,
} from "./types.ts";

export const MAX_FRAME_BYTES = 8 * 1024 * 1024;
export const MAX_BATCH_SIZE = 256;
export const DEFAULT_INGEST_PATH = "/api/traces/ingest";
export const DEFAULT_TRACE_LEVELS_PATH = "/api/traces/levels";

export type ResolvedEndpoint =
  | {
      kind: "http";
      url: string;
      token?: string;
      projectDir?: string;
      traceLevelsUrl?: string;
    }
  | {
      kind: "tcp";
      host: string;
      port: number;
      token: string;
      projectDir: string;
      traceLevelsUrl?: string;
    };

const LOOPBACK_ADDR_RE = /^127\.0\.0\.1:(\d{1,5})$/;
const HEX_TOKEN_RE = /^[0-9a-f]{64}$/;

export function normalizeIngestUrl(rawUrl: string): string {
  const parsed = new URL(rawUrl);
  if (parsed.pathname === "" || parsed.pathname === "/") {
    parsed.pathname = DEFAULT_INGEST_PATH;
  }
  return parsed.toString();
}

export function readReceiverDescriptor(projectDir: string): ReceiverDescriptor | null {
  const candidates = [
    path.join(projectDir, ".spec-editor", "runtime", "tracestorage", "receiver.json"),
    path.join(projectDir, "runtime", "tracestorage", "receiver.json"),
  ];
  for (const descriptorPath of candidates) {
    try {
      const stat = lstatSync(descriptorPath);
      if (!stat.isFile()) {
        continue;
      }
      const raw = readFileSync(descriptorPath, "utf8");
      const parsed = JSON.parse(raw) as ReceiverDescriptor;
      if (parsed.version !== 1) {
        continue;
      }
      if (parsed.state !== "ready") {
        continue;
      }
      if (parsed.mode && parsed.mode !== "receiver") {
        continue;
      }
      return parsed;
    } catch {
      continue;
    }
  }
  return null;
}

export function resolveEndpoint(
  receiverUrl?: string,
  projectDir?: string,
  token?: string,
): ResolvedEndpoint | null {
  const envUrl = receiverUrl ?? process.env.SPEC_EDITOR_RECEIVER_URL;
  const envProject = projectDir ?? process.env.SPEC_EDITOR_PROJECT;
  const envToken = token ?? process.env.SPEC_EDITOR_TOKEN;

  if (envUrl && envUrl.trim() !== "") {
    try {
      return {
        kind: "http",
        url: normalizeIngestUrl(envUrl.trim()),
        token: envToken?.trim() || undefined,
        projectDir: envProject?.trim() || undefined,
      };
    } catch {
      return null;
    }
  }

  if (envProject && envProject.trim() !== "") {
    const desc = readReceiverDescriptor(envProject.trim());
    if (!desc) {
      return null;
    }
    if (desc.ingest_url && desc.ingest_url.trim() !== "") {
      try {
        return {
          kind: "http",
          url: normalizeIngestUrl(desc.ingest_url.trim()),
          token: desc.token || envToken || undefined,
          projectDir: envProject.trim(),
          traceLevelsUrl: desc.trace_levels_url?.trim() || undefined,
        };
      } catch {
        // Fall through to TCP address if present.
      }
    }
    if (desc.address && desc.token && HEX_TOKEN_RE.test(desc.token)) {
      const match = LOOPBACK_ADDR_RE.exec(desc.address);
      if (match) {
        const port = Number(match[1]);
        if (port > 0 && port < 65536) {
          return {
            kind: "tcp",
            host: "127.0.0.1",
            port,
            token: desc.token,
            projectDir: envProject.trim(),
            traceLevelsUrl: desc.trace_levels_url?.trim() || undefined,
          };
        }
      }
    }
  }

  return null;
}

export async function sendBatch(
  endpoint: ResolvedEndpoint,
  events: RuntimeTraceEvent[],
  options: { timeoutMs: number; httpFormat?: "json" | "ndjson"; requestId?: string },
): Promise<void> {
  if (events.length === 0) {
    return;
  }
  const requestId = options.requestId ?? randomUUID();
  if (endpoint.kind === "http") {
    await sendHttpBatch(endpoint, events, requestId, options.timeoutMs, options.httpFormat ?? "json");
  } else {
    await sendTcpBatch(endpoint, events, requestId, options.timeoutMs);
  }
}

function sendHttpBatch(
  endpoint: Extract<ResolvedEndpoint, { kind: "http" }>,
  events: RuntimeTraceEvent[],
  requestId: string,
  timeoutMs: number,
  format: "json" | "ndjson",
): Promise<void> {
  return new Promise((resolve, reject) => {
    const target = new URL(endpoint.url);
    const isHttps = target.protocol === "https:";
    const body =
      format === "ndjson"
        ? events.map((ev) => JSON.stringify(ev)).join("\n") + "\n"
        : JSON.stringify({
            request_id: requestId,
            events,
            operations: events,
          });
    const bodyBytes = Buffer.from(body, "utf8");
    if (bodyBytes.byteLength > MAX_FRAME_BYTES) {
      reject(new Error("trace ingest payload exceeds 8MiB"));
      return;
    }

    const headers: Record<string, string | number> = {
      "Content-Type": format === "ndjson" ? "application/x-ndjson" : "application/json",
      "Content-Length": bodyBytes.byteLength,
      "X-Spec-Editor-Request-Id": requestId,
    };
    if (endpoint.token) {
      headers["Authorization"] = `Bearer ${endpoint.token}`;
    }
    if (endpoint.projectDir) {
      headers["X-Spec-Editor-Project"] = endpoint.projectDir;
    }

    const transport = isHttps ? https : http;
    const req = transport.request(
      {
        hostname: target.hostname,
        port: target.port ? Number(target.port) : isHttps ? 443 : 80,
        path: `${target.pathname}${target.search}`,
        method: "POST",
        headers,
        timeout: timeoutMs,
      },
      (res) => {
        res.resume();
        res.on("end", () => {
          const status = res.statusCode ?? 0;
          if (status >= 200 && status < 300) {
            resolve();
          } else {
            reject(new Error(`trace ingest HTTP status ${status}`));
          }
        });
      },
    );

    req.on("timeout", () => {
      req.destroy(new Error("trace ingest HTTP timeout"));
    });
    req.on("error", reject);
    req.write(bodyBytes);
    req.end();
  });
}

function sendTcpBatch(
  endpoint: Extract<ResolvedEndpoint, { kind: "tcp" }>,
  events: RuntimeTraceEvent[],
  requestId: string,
  timeoutMs: number,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const payload = Buffer.from(
      JSON.stringify({
        token: endpoint.token,
        request_id: requestId,
        operations: events,
      }),
      "utf8",
    );
    if (payload.byteLength > MAX_FRAME_BYTES) {
      reject(new Error("receiver frame exceeds 8MiB"));
      return;
    }

    const header = Buffer.alloc(4);
    header.writeUInt32BE(payload.byteLength, 0);

    const socket = net.createConnection({ host: endpoint.host, port: endpoint.port });
    let settled = false;
    const chunks: Buffer[] = [];
    let totalLen = 0;
    let expectedLen: number | null = null;

    const finish = (err?: Error) => {
      if (settled) {
        return;
      }
      settled = true;
      socket.destroy();
      if (err) {
        reject(err);
      } else {
        resolve();
      }
    };

    socket.setNoDelay(true);
    socket.setTimeout(timeoutMs, () => finish(new Error("receiver TCP timeout")));
    socket.on("error", (err) => finish(err));

    socket.on("connect", () => {
      socket.write(Buffer.concat([header, payload]));
    });

    socket.on("data", (chunk: Buffer) => {
      chunks.push(chunk);
      totalLen += chunk.byteLength;
      if (expectedLen === null && totalLen >= 4) {
        const buf = Buffer.concat(chunks, totalLen);
        expectedLen = buf.readUInt32BE(0);
        if (expectedLen > MAX_FRAME_BYTES) {
          finish(new Error("receiver ACK frame exceeds 8MiB"));
          return;
        }
      }
      if (expectedLen !== null && totalLen >= 4 + expectedLen) {
        const buf = Buffer.concat(chunks, totalLen);
        const ackRaw = buf.subarray(4, 4 + expectedLen).toString("utf8");
        try {
          const ack = JSON.parse(ackRaw) as { Ok?: unknown; Err?: string };
          if (ack && typeof ack === "object" && "Err" in ack && ack.Err) {
            finish(new Error(String(ack.Err)));
          } else {
            finish();
          }
        } catch (err) {
          finish(err instanceof Error ? err : new Error("invalid receiver ACK JSON"));
        }
      }
    });

    socket.on("close", () => {
      if (!settled) {
        finish(new Error("receiver disconnected before ACK"));
      }
    });
  });
}

// @implements COM-3194.sync_ts_go_trace_levels
export function normalizeTraceLevel(raw: unknown): TraceLevel | null {
  if (typeof raw !== "string") {
    return null;
  }
  const normalized = raw.trim().toLowerCase();
  if (
    normalized === "off" ||
    normalized === "error" ||
    normalized === "warn" ||
    normalized === "info" ||
    normalized === "debug"
  ) {
    return normalized;
  }
  if (normalized === "trace") {
    return "debug";
  }
  return null;
}

// @implements COM-3194.sync_ts_go_trace_levels
export function resolveTraceLevelsUrl(
  endpoint: ResolvedEndpoint | null,
  host?: string,
  explicitUrl?: string,
): string | null {
  const rawExplicit = explicitUrl ?? process.env.SPEC_EDITOR_TRACE_LEVELS_URL ?? endpoint?.traceLevelsUrl;
  let parsed: URL | null = null;

  if (rawExplicit && rawExplicit.trim() !== "") {
    try {
      parsed = new URL(rawExplicit.trim());
      if (parsed.pathname === "" || parsed.pathname === "/") {
        parsed.pathname = DEFAULT_TRACE_LEVELS_PATH;
      }
    } catch {
      return null;
    }
  } else if (endpoint && endpoint.kind === "http") {
    try {
      parsed = new URL(endpoint.url);
      parsed.pathname = DEFAULT_TRACE_LEVELS_PATH;
      parsed.search = "";
    } catch {
      return null;
    }
  } else {
    return null;
  }

  if (host && host.trim() !== "" && !parsed.searchParams.has("host")) {
    parsed.searchParams.set("host", host.trim());
  }
  return parsed.toString();
}

function parseOverrideEntry(
  raw: unknown,
  fallbackElementId: string | undefined,
  host: string | undefined,
  nowMs: number,
): RemoteTraceLevelOverride | null {
  if (typeof raw === "string") {
    if (!fallbackElementId) {
      return null;
    }
    const level = normalizeTraceLevel(raw);
    return level ? { elementId: fallbackElementId, level } : null;
  }
  if (!raw || typeof raw !== "object") {
    return null;
  }
  const rec = raw as Record<string, unknown>;
  const elementRaw = rec.element ?? rec.element_id ?? fallbackElementId;
  if (typeof elementRaw !== "string" || elementRaw.trim() === "") {
    return null;
  }
  const entryHost = typeof rec.host === "string" ? rec.host.trim() : "";
  if (host && entryHost && entryHost !== "*" && entryHost !== host) {
    return null;
  }
  const level = normalizeTraceLevel(rec.level);
  if (!level) {
    return null;
  }
  const expiresRaw = rec.ttl_expires_ms ?? rec.expires_ms;
  let ttlExpiresMs: number | undefined;
  if (typeof expiresRaw === "number" && Number.isFinite(expiresRaw)) {
    if (expiresRaw <= nowMs) {
      return null;
    }
    ttlExpiresMs = expiresRaw;
  }
  return {
    elementId: elementRaw.trim(),
    level,
    ttlExpiresMs,
  };
}

// @implements COM-3194.sync_ts_go_trace_levels
export function parseTraceLevelsPayload(
  payload: unknown,
  options?: { host?: string; nowMs?: number },
): RemoteTraceLevelOverride[] {
  const nowMs = options?.nowMs ?? Date.now();
  const host = options?.host;
  const results: RemoteTraceLevelOverride[] = [];

  const collectContainer = (container: unknown) => {
    if (Array.isArray(container)) {
      for (const item of container) {
        const parsed = parseOverrideEntry(item, undefined, host, nowMs);
        if (parsed) {
          results.push(parsed);
        }
      }
      return;
    }
    if (container && typeof container === "object") {
      for (const [key, value] of Object.entries(container as Record<string, unknown>)) {
        const parsed = parseOverrideEntry(value, key, host, nowMs);
        if (parsed) {
          results.push(parsed);
        }
      }
    }
  };

  if (Array.isArray(payload)) {
    collectContainer(payload);
    return results;
  }
  if (payload && typeof payload === "object") {
    const obj = payload as Record<string, unknown>;
    if ("levels" in obj) {
      collectContainer(obj.levels);
      return results;
    }
    if ("overrides" in obj) {
      collectContainer(obj.overrides);
      return results;
    }
    if ("settings" in obj) {
      collectContainer(obj.settings);
      return results;
    }
    collectContainer(obj);
  }
  return results;
}

// @implements COM-3194.sync_ts_go_trace_levels
export function fetchTraceLevels(
  url: string,
  options: { timeoutMs: number; token?: string; projectDir?: string; host?: string },
): Promise<RemoteTraceLevelOverride[]> {
  return new Promise((resolve, reject) => {
    let target: URL;
    try {
      target = new URL(url);
    } catch (err) {
      reject(err instanceof Error ? err : new Error("invalid trace levels URL"));
      return;
    }
    const isHttps = target.protocol === "https:";
    const headers: Record<string, string> = {
      Accept: "application/json",
    };
    if (options.token) {
      headers["Authorization"] = `Bearer ${options.token}`;
    }
    if (options.projectDir) {
      headers["X-Spec-Editor-Project"] = options.projectDir;
    }

    const transport = isHttps ? https : http;
    const req = transport.request(
      {
        hostname: target.hostname,
        port: target.port ? Number(target.port) : isHttps ? 443 : 80,
        path: `${target.pathname}${target.search}`,
        method: "GET",
        headers,
        timeout: options.timeoutMs,
      },
      (res) => {
        const chunks: Buffer[] = [];
        let totalBytes = 0;
        res.on("data", (chunk: Buffer) => {
          totalBytes += chunk.byteLength;
          if (totalBytes <= MAX_FRAME_BYTES) {
            chunks.push(chunk);
          }
        });
        res.on("end", () => {
          const status = res.statusCode ?? 0;
          if (status < 200 || status >= 300) {
            reject(new Error(`trace levels HTTP status ${status}`));
            return;
          }
          if (totalBytes > MAX_FRAME_BYTES) {
            reject(new Error("trace levels response exceeds 8MiB"));
            return;
          }
          try {
            const raw = Buffer.concat(chunks, totalBytes).toString("utf8");
            const parsed = raw.trim() ? JSON.parse(raw) : [];
            resolve(parseTraceLevelsPayload(parsed, { host: options.host }));
          } catch (err) {
            reject(err instanceof Error ? err : new Error("invalid trace levels JSON"));
          }
        });
      },
    );

    req.on("timeout", () => {
      req.destroy(new Error("trace levels HTTP timeout"));
    });
    req.on("error", reject);
    req.end();
  });
}
