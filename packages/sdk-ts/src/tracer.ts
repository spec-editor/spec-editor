// @implements COM-3163
// @implements COM-3163.emit_multilang_runtime_trace
// @implements COM-3194
// @implements COM-3194.sync_ts_go_trace_levels
// Core runtime tracer with AsyncLocalStorage span propagation, bounded ring buffer,
// per-element trace-level caching and se-server sync, recursive self-instrumentation guard, and no-op fallback.

import { AsyncLocalStorage } from "node:async_hooks";
import { randomUUID } from "node:crypto";
import os from "node:os";
import {
  MAX_BATCH_SIZE,
  fetchTraceLevels,
  resolveEndpoint,
  resolveTraceLevelsUrl,
  sendBatch,
} from "./transport.ts";
import type {
  EventKind,
  Outcome,
  RuntimeTraceEvent,
  SpanContext,
  SpanOptions,
  TraceLevel,
  TracerConfig,
  TracerStats,
} from "./types.ts";

const LEVEL_RANK: Record<TraceLevel, number> = {
  off: 0,
  error: 1,
  warn: 2,
  info: 3,
  debug: 4,
};

interface LevelCacheEntry {
  level: TraceLevel;
  expiresAt: number;
}

function nowIsoUtc(): string {
  return new Date().toISOString();
}

function parseEnvLevels(): Map<string, TraceLevel> {
  const result = new Map<string, TraceLevel>();
  const raw = process.env.SPEC_EDITOR_TRACE_LEVELS;
  if (!raw) {
    return result;
  }
  for (const part of raw.split(",")) {
    const trimmed = part.trim();
    if (!trimmed) {
      continue;
    }
    const eq = trimmed.indexOf("=");
    if (eq <= 0) {
      continue;
    }
    const id = trimmed.slice(0, eq).trim();
    const level = trimmed.slice(eq + 1).trim().toLowerCase() as TraceLevel;
    if (id && level in LEVEL_RANK) {
      result.set(id, level);
    }
  }
  return result;
}

export class Tracer {
  private config: Required<
    Pick<
      TracerConfig,
      | "host"
      | "bufferCapacity"
      | "batchSize"
      | "flushIntervalMs"
      | "timeoutMs"
      | "defaultLevel"
      | "levelCacheTtlMs"
      | "levelSyncIntervalMs"
      | "httpFormat"
      | "disableExitHooks"
    >
  > &
    Pick<TracerConfig, "receiverUrl" | "token" | "projectDir" | "traceLevelsUrl">;

  private readonly storage = new AsyncLocalStorage<SpanContext>();
  private readonly buffer: RuntimeTraceEvent[] = [];
  private readonly levelCache = new Map<string, LevelCacheEntry>();
  private readonly remoteLevelCache = new Map<string, LevelCacheEntry>();
  private readonly registeredModules = new Set<string>();
  private readonly stats: TracerStats = {
    enqueued: 0,
    sent: 0,
    dropped: 0,
    transportErrors: 0,
    suppressed: 0,
  };

  private flushTimer: ReturnType<typeof setInterval> | null = null;
  private levelSyncTimer: ReturnType<typeof setInterval> | null = null;
  private flushInFlight: Promise<void> | null = null;
  private syncInFlight: Promise<boolean> | null = null;
  private remoteCacheExpiresAt = 0;
  private transportDepth = 0;
  private closed = false;
  private exitHookRegistered = false;

  private get inTransport(): boolean {
    return this.transportDepth > 0;
  }

  constructor(config: TracerConfig = {}) {
    this.config = this.normalizeConfig(config);
    this.loadEnvLevels();
    this.startTimer();
    this.startLevelSyncTimer();
    this.registerExitHooks();
  }

  private normalizeConfig(config: TracerConfig) {
    const capacity = Math.max(1, config.bufferCapacity ?? 1024);
    const batchSize = Math.min(MAX_BATCH_SIZE, Math.max(1, config.batchSize ?? 64));
    const flushIntervalMs = config.flushIntervalMs ?? 250;
    const levelCacheTtlMs = config.levelCacheTtlMs ?? 5000;
    const levelSyncIntervalMs =
      config.levelSyncIntervalMs ?? (flushIntervalMs > 0 ? levelCacheTtlMs : 0);
    return {
      receiverUrl: config.receiverUrl,
      token: config.token,
      projectDir: config.projectDir,
      traceLevelsUrl: config.traceLevelsUrl,
      host: config.host ?? os.hostname(),
      bufferCapacity: capacity,
      batchSize,
      flushIntervalMs,
      timeoutMs: config.timeoutMs ?? 2000,
      defaultLevel: config.defaultLevel ?? "info",
      levelCacheTtlMs,
      levelSyncIntervalMs,
      httpFormat: config.httpFormat ?? "json",
      disableExitHooks: config.disableExitHooks ?? false,
    };
  }

  private loadEnvLevels(): void {
    const ttl = this.config.levelCacheTtlMs;
    const expiresAt = ttl > 0 ? Date.now() + ttl : Number.POSITIVE_INFINITY;
    for (const [id, level] of parseEnvLevels()) {
      this.levelCache.set(id, { level, expiresAt });
    }
  }

  private startTimer(): void {
    if (this.flushTimer) {
      clearInterval(this.flushTimer);
      this.flushTimer = null;
    }
    if (this.config.flushIntervalMs > 0 && !this.closed) {
      this.flushTimer = setInterval(() => {
        void this.flush();
      }, this.config.flushIntervalMs);
      this.flushTimer.unref();
    }
  }

  private startLevelSyncTimer(): void {
    if (this.levelSyncTimer) {
      clearInterval(this.levelSyncTimer);
      this.levelSyncTimer = null;
    }
    if (this.config.levelSyncIntervalMs > 0 && !this.closed) {
      this.levelSyncTimer = setInterval(() => {
        void this.syncTraceLevels(true);
      }, this.config.levelSyncIntervalMs);
      this.levelSyncTimer.unref();
    }
  }

  private registerExitHooks(): void {
    if (this.config.disableExitHooks || this.exitHookRegistered) {
      return;
    }
    this.exitHookRegistered = true;
    process.once("beforeExit", () => {
      void this.flush();
    });
  }

  configure(config: TracerConfig): void {
    this.closed = false;
    this.config = this.normalizeConfig(config);
    this.levelCache.clear();
    this.remoteLevelCache.clear();
    this.remoteCacheExpiresAt = 0;
    this.loadEnvLevels();
    this.startTimer();
    this.startLevelSyncTimer();
  }

  isAttached(): boolean {
    return (
      resolveEndpoint(
        this.config.receiverUrl,
        this.config.projectDir,
        this.config.token,
      ) !== null
    );
  }

  setTraceLevel(elementId: string, level: TraceLevel, ttlMs?: number): void {
    const ttl = ttlMs ?? this.config.levelCacheTtlMs;
    const expiresAt = ttl > 0 ? Date.now() + ttl : Number.POSITIVE_INFINITY;
    this.levelCache.set(elementId, { level, expiresAt });
  }

  // @implements COM-3194.sync_ts_go_trace_levels
  async syncTraceLevels(force = false): Promise<boolean> {
    if (this.closed) {
      return false;
    }
    const now = Date.now();
    if (!force && now <= this.remoteCacheExpiresAt) {
      return true;
    }
    if (this.syncInFlight) {
      return this.syncInFlight;
    }

    const endpoint = resolveEndpoint(
      this.config.receiverUrl,
      this.config.projectDir,
      this.config.token,
    );
    const levelsUrl = resolveTraceLevelsUrl(
      endpoint,
      this.config.host,
      this.config.traceLevelsUrl,
    );
    if (!levelsUrl) {
      return false;
    }

    const run = async (): Promise<boolean> => {
      this.transportDepth += 1;
      try {
        const overrides = await fetchTraceLevels(levelsUrl, {
          timeoutMs: this.config.timeoutMs,
          token: endpoint?.token ?? this.config.token ?? process.env.SPEC_EDITOR_TOKEN,
          projectDir: endpoint?.projectDir ?? this.config.projectDir ?? process.env.SPEC_EDITOR_PROJECT,
          host: this.config.host,
        });
        const fetchedAt = Date.now();
        const ttl = this.config.levelCacheTtlMs;
        const cacheExpiresAt = ttl > 0 ? fetchedAt + ttl : Number.POSITIVE_INFINITY;
        this.remoteLevelCache.clear();
        for (const item of overrides) {
          const entryExpiresAt =
            item.ttlExpiresMs !== undefined
              ? Math.min(cacheExpiresAt, item.ttlExpiresMs)
              : cacheExpiresAt;
          if (entryExpiresAt > fetchedAt) {
            this.remoteLevelCache.set(item.elementId, {
              level: item.level,
              expiresAt: entryExpiresAt,
            });
          }
        }
        this.remoteCacheExpiresAt = cacheExpiresAt;
        return true;
      } catch {
        // Keep still-valid cached entries on transient sync errors; never block or throw.
        const failedAt = Date.now();
        for (const [id, entry] of this.remoteLevelCache) {
          if (failedAt > entry.expiresAt) {
            this.remoteLevelCache.delete(id);
          }
        }
        return false;
      } finally {
        this.transportDepth -= 1;
      }
    };

    this.syncInFlight = run().finally(() => {
      this.syncInFlight = null;
    });
    return this.syncInFlight;
  }

  // @implements COM-3194.sync_ts_go_trace_levels
  getTraceLevel(elementId: string): TraceLevel {
    const now = Date.now();
    const entry = this.levelCache.get(elementId);
    if (entry) {
      if (now <= entry.expiresAt) {
        return entry.level;
      }
      this.levelCache.delete(elementId);
    }

    if (
      this.config.levelSyncIntervalMs > 0 &&
      !this.closed &&
      !this.syncInFlight &&
      now > this.remoteCacheExpiresAt
    ) {
      void this.syncTraceLevels();
    }

    const remoteEntry = this.remoteLevelCache.get(elementId);
    if (remoteEntry) {
      if (now <= remoteEntry.expiresAt) {
        return remoteEntry.level;
      }
      this.remoteLevelCache.delete(elementId);
    }

    const envLevel = parseEnvLevels().get(elementId);
    if (envLevel) {
      this.setTraceLevel(elementId, envLevel);
      return envLevel;
    }
    return this.config.defaultLevel;
  }

  clearTraceLevels(): void {
    this.levelCache.clear();
    this.remoteLevelCache.clear();
    this.remoteCacheExpiresAt = 0;
  }

  implementsModule(elementId: string): void {
    if (elementId) {
      this.registeredModules.add(elementId);
    }
  }

  getRegisteredModules(): string[] {
    return Array.from(this.registeredModules);
  }

  currentContext(): SpanContext | undefined {
    return this.storage.getStore();
  }

  getStats(): TracerStats {
    return { ...this.stats };
  }

  bufferedCount(): number {
    return this.buffer.length;
  }

  private shouldEmit(elementId: string, eventLevel: Exclude<TraceLevel, "off">): boolean {
    const effective = this.getTraceLevel(elementId);
    if (effective === "off") {
      return false;
    }
    return LEVEL_RANK[effective] >= LEVEL_RANK[eventLevel];
  }

  enqueue(event: RuntimeTraceEvent): boolean {
    if (this.closed || this.inTransport) {
      this.stats.suppressed += 1;
      return false;
    }
    if (!this.shouldEmit(event.element_id, event.level)) {
      this.stats.suppressed += 1;
      return false;
    }
    if (!this.isAttached()) {
      return false;
    }
    if (this.buffer.length >= this.config.bufferCapacity) {
      this.buffer.shift();
      this.stats.dropped += 1;
    }
    this.buffer.push(event);
    this.stats.enqueued += 1;
    if (this.buffer.length >= this.config.batchSize) {
      void this.flush();
    }
    return true;
  }

  emit(
    elementId: string,
    operation: string,
    eventKind: EventKind,
    level: Exclude<TraceLevel, "off"> = "info",
    options?: {
      outcome?: Outcome;
      durationMs?: number;
      payload?: Record<string, unknown>;
      runId?: string;
      spanId?: string;
      parentSpanId?: string | null;
    },
  ): boolean {
    const parent = this.storage.getStore();
    const traceEvent: RuntimeTraceEvent = {
      element_id: elementId,
      operation,
      event: eventKind,
      level,
      ts: nowIsoUtc(),
      run_id: options?.runId ?? parent?.runId ?? randomUUID(),
      span_id: options?.spanId ?? randomUUID(),
      parent_span_id:
        options?.parentSpanId !== undefined
          ? options.parentSpanId
          : (parent?.spanId ?? null),
      payload: options?.payload ?? {},
      host: this.config.host,
    };
    if (options?.outcome !== undefined) {
      traceEvent.outcome = options.outcome;
    }
    if (options?.durationMs !== undefined) {
      traceEvent.duration_ms = Math.round(Math.max(0, options.durationMs) * 1000) / 1000;
    }
    return this.enqueue(traceEvent);
  }

  traceSpan<T>(
    elementId: string,
    operation: string,
    fn: () => T,
    options?: Omit<SpanOptions, "operation">,
  ): T {
    if (this.closed || this.inTransport || !this.isAttached()) {
      return fn();
    }
    const level = this.getTraceLevel(elementId);
    if (level === "off") {
      this.stats.suppressed += 1;
      return fn();
    }

    const parent = this.storage.getStore();
    const runId = parent?.runId ?? randomUUID();
    const spanId = randomUUID();
    const parentSpanId = parent?.spanId ?? null;
    const basePayload = options?.payload ? { ...options.payload } : {};
    const startedAt = performance.now();

    if (!options?.silent && level === "debug") {
      this.enqueue({
        element_id: elementId,
        operation,
        event: "op/started",
        level: "debug",
        ts: nowIsoUtc(),
        run_id: runId,
        span_id: spanId,
        parent_span_id: parentSpanId,
        payload: basePayload,
        host: this.config.host,
      });
    }

    const recordFinish = (outcome: Outcome, err?: unknown) => {
      const durationMs = Math.round(Math.max(0, performance.now() - startedAt) * 1000) / 1000;
      const payload: Record<string, unknown> = { ...basePayload };
      if (err !== undefined) {
        if (err instanceof Error) {
          payload.error_type = err.name;
          payload.error = err.message;
        } else {
          payload.error = String(err);
        }
      }
      this.enqueue({
        element_id: elementId,
        operation,
        event: outcome === "error" ? "op/failed" : "op/finished",
        level: outcome === "error" ? "error" : "info",
        ts: nowIsoUtc(),
        run_id: runId,
        span_id: spanId,
        parent_span_id: parentSpanId,
        outcome,
        duration_ms: durationMs,
        payload,
        host: this.config.host,
      });
    };

    return this.storage.run({ runId, spanId }, () => {
      try {
        const result = fn();
        if (
          result !== null &&
          (typeof result === "object" || typeof result === "function") &&
          typeof (result as unknown as PromiseLike<unknown>).then === "function"
        ) {
          return Promise.resolve(result).then(
            (resolved) => {
              recordFinish("ok");
              return resolved;
            },
            (err) => {
              recordFinish("error", err);
              throw err;
            },
          ) as unknown as T;
        }
        recordFinish("ok");
        return result;
      } catch (err) {
        recordFinish("error", err);
        throw err;
      }
    });
  }

  implementsElement<TArgs extends unknown[], TResult>(
    elementId: string,
    fn: (...args: TArgs) => TResult,
    options?: SpanOptions,
  ): (...args: TArgs) => TResult {
    const operation = options?.operation ?? (fn.name || "call");
    const tracer = this;
    const wrapped = function (this: unknown, ...args: TArgs): TResult {
      return tracer.traceSpan(
        elementId,
        operation,
        () => fn.apply(this, args),
        { silent: options?.silent, payload: options?.payload },
      );
    };
    Object.defineProperty(wrapped, "name", { value: fn.name || operation });
    return wrapped;
  }

  implementsDecorator(elementId: string, options?: SpanOptions) {
    const tracer = this;
    return function decorator(
      targetOrMethod: unknown,
      propertyKeyOrContext: unknown,
      descriptor?: PropertyDescriptor,
    ): unknown {
      // TC39 Stage 3 method decorator: (value, context)
      if (
        typeof targetOrMethod === "function" &&
        propertyKeyOrContext &&
        typeof propertyKeyOrContext === "object" &&
        "kind" in propertyKeyOrContext &&
        (propertyKeyOrContext as { kind: string }).kind === "method"
      ) {
        const ctx = propertyKeyOrContext as unknown as { name: string | symbol };
        const opName = options?.operation ?? String(ctx.name);
        return tracer.implementsElement(
          elementId,
          targetOrMethod as (...args: unknown[]) => unknown,
          { ...options, operation: opName },
        );
      }
      // Legacy TypeScript experimental method decorator: (target, propertyKey, descriptor)
      if (descriptor && typeof descriptor.value === "function") {
        const opName = options?.operation ?? String(propertyKeyOrContext);
        descriptor.value = tracer.implementsElement(
          elementId,
          descriptor.value as (...args: unknown[]) => unknown,
          { ...options, operation: opName },
        );
        return descriptor;
      }
      return targetOrMethod;
    };
  }

  async flush(): Promise<void> {
    if (this.flushInFlight) {
      return this.flushInFlight;
    }
    if (this.buffer.length === 0) {
      return;
    }
    const run = async () => {
      this.transportDepth += 1;
      try {
        while (this.buffer.length > 0) {
          const endpoint = resolveEndpoint(
            this.config.receiverUrl,
            this.config.projectDir,
            this.config.token,
          );
          if (!endpoint) {
            // Unattached: drop queued events safely rather than growing unboundedly.
            this.buffer.length = 0;
            return;
          }
          const batch = this.buffer.splice(0, this.config.batchSize);
          try {
            await sendBatch(endpoint, batch, {
              timeoutMs: this.config.timeoutMs,
              httpFormat: this.config.httpFormat,
            });
            this.stats.sent += batch.length;
          } catch {
            this.stats.transportErrors += 1;
            // Never crash or block host application on transport error.
            break;
          }
        }
      } finally {
        this.transportDepth -= 1;
      }
    };
    this.flushInFlight = run().finally(() => {
      this.flushInFlight = null;
    });
    return this.flushInFlight;
  }

  async shutdown(): Promise<void> {
    if (this.flushTimer) {
      clearInterval(this.flushTimer);
      this.flushTimer = null;
    }
    if (this.levelSyncTimer) {
      clearInterval(this.levelSyncTimer);
      this.levelSyncTimer = null;
    }
    await this.flush();
    this.closed = true;
  }
}
