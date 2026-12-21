// @implements COM-3163
// @implements COM-3194
// Canonical types for the TypeScript/JavaScript Spec-Editor runtime tracing SDK.

export type TraceLevel = "off" | "error" | "warn" | "info" | "debug";

export type EventKind = "op/started" | "op/finished" | "op/failed" | "log";

export type Outcome = "ok" | "error" | "empty" | "refused";

export interface RuntimeTraceEvent {
  element_id: string;
  operation: string;
  event: EventKind;
  level: Exclude<TraceLevel, "off">;
  ts: string;
  run_id: string;
  span_id: string;
  parent_span_id: string | null;
  outcome?: Outcome;
  duration_ms?: number;
  payload: Record<string, unknown>;
  host: string;
}

export interface ReceiverDescriptor {
  version: number;
  project: string;
  pid?: number;
  state: string;
  mode?: string;
  address?: string;
  token?: string;
  ingest_url?: string;
  trace_levels_url?: string;
  generation?: string;
}

export interface RemoteTraceLevelOverride {
  elementId: string;
  level: TraceLevel;
  ttlExpiresMs?: number;
}

export interface TracerConfig {
  /** Explicit HTTP trace ingest URL (overrides SPEC_EDITOR_RECEIVER_URL). */
  receiverUrl?: string;
  /** Optional bearer token for HTTP trace ingest (overrides SPEC_EDITOR_TOKEN). */
  token?: string;
  /** Project root containing runtime/tracestorage/receiver.json (overrides SPEC_EDITOR_PROJECT). */
  projectDir?: string;
  /** Host identifier attached to emitted events. Defaults to os.hostname(). */
  host?: string;
  /** Maximum events held in the bounded ring buffer before dropping oldest. Default: 1024. */
  bufferCapacity?: number;
  /** Maximum events sent per batch (tracestorage cap is 256). Default: 64. */
  batchSize?: number;
  /** Periodic flush interval in milliseconds (0 disables timer). Default: 250. */
  flushIntervalMs?: number;
  /** Per-request network timeout in milliseconds. Default: 2000. */
  timeoutMs?: number;
  /** Default trace level for elements without an explicit override. Default: "info". */
  defaultLevel?: TraceLevel;
  /** Cache TTL for per-element trace level overrides in milliseconds. Default: 5000. */
  levelCacheTtlMs?: number;
  /** Optional HTTP URL for syncing per-element trace level overrides from se-server (overrides SPEC_EDITOR_TRACE_LEVELS_URL). */
  traceLevelsUrl?: string;
  /** Periodic background trace level sync interval in milliseconds (0 disables automatic sync). Defaults to levelCacheTtlMs when flushIntervalMs > 0, else 0. */
  levelSyncIntervalMs?: number;
  /** Wire format for HTTP ingest: "json" (default) or "ndjson". */
  httpFormat?: "json" | "ndjson";
  /** Disable process exit flush hooks (useful in unit tests). */
  disableExitHooks?: boolean;
}

export interface SpanOptions {
  /** Operation name; defaults to the wrapped function name or "call". */
  operation?: string;
  /** When true, suppresses op/started and only emits completion/failure. */
  silent?: boolean;
  /** Optional static metadata merged into event.payload. */
  payload?: Record<string, unknown>;
}

export interface SpanContext {
  runId: string;
  spanId: string;
}

export interface TracerStats {
  enqueued: number;
  sent: number;
  dropped: number;
  transportErrors: number;
  suppressed: number;
}
