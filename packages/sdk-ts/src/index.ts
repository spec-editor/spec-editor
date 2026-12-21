// @implements COM-3163
// @implements COM-3163.emit_multilang_runtime_trace
// @implements COM-3194
// @implements COM-3194.sync_ts_go_trace_levels
// Public entry point for @spec-editor/trace-sdk (TypeScript and JavaScript).

import { Tracer } from "./tracer.ts";
import type { EventKind, Outcome, SpanOptions, TraceLevel, TracerConfig } from "./types.ts";

export { Tracer } from "./tracer.ts";
export {
  DEFAULT_INGEST_PATH,
  DEFAULT_TRACE_LEVELS_PATH,
  MAX_BATCH_SIZE,
  MAX_FRAME_BYTES,
  fetchTraceLevels,
  normalizeIngestUrl,
  normalizeTraceLevel,
  parseTraceLevelsPayload,
  readReceiverDescriptor,
  resolveEndpoint,
  resolveTraceLevelsUrl,
  sendBatch,
} from "./transport.ts";
export type { ResolvedEndpoint } from "./transport.ts";
export type {
  EventKind,
  Outcome,
  ReceiverDescriptor,
  RemoteTraceLevelOverride,
  RuntimeTraceEvent,
  SpanContext,
  SpanOptions,
  TraceLevel,
  TracerConfig,
  TracerStats,
} from "./types.ts";

const defaultTracer = new Tracer();

export function getDefaultTracer(): Tracer {
  return defaultTracer;
}

export function configure(config: TracerConfig): void {
  defaultTracer.configure(config);
}

export function implementsElement<TArgs extends unknown[], TResult>(
  elementId: string,
  fn: (...args: TArgs) => TResult,
  options?: SpanOptions,
): (...args: TArgs) => TResult {
  return defaultTracer.implementsElement(elementId, fn, options);
}

export function implementsDecorator(elementId: string, options?: SpanOptions) {
  return defaultTracer.implementsDecorator(elementId, options);
}

export function implementsModule(elementId: string): void {
  defaultTracer.implementsModule(elementId);
}

export function traceSpan<T>(
  elementId: string,
  operation: string,
  fn: () => T,
  options?: Omit<SpanOptions, "operation">,
): T {
  return defaultTracer.traceSpan(elementId, operation, fn, options);
}

export function emitRuntimeEvent(
  elementId: string,
  operation: string,
  eventKind: EventKind,
  level: Exclude<TraceLevel, "off"> = "info",
  options?: {
    outcome?: Outcome;
    durationMs?: number;
    payload?: Record<string, unknown>;
  },
): boolean {
  return defaultTracer.emit(elementId, operation, eventKind, level, options);
}

export function setTraceLevel(elementId: string, level: TraceLevel, ttlMs?: number): void {
  defaultTracer.setTraceLevel(elementId, level, ttlMs);
}

export function getTraceLevel(elementId: string): TraceLevel {
  return defaultTracer.getTraceLevel(elementId);
}

// @implements COM-3194.sync_ts_go_trace_levels
export async function syncTraceLevels(force?: boolean): Promise<boolean> {
  return defaultTracer.syncTraceLevels(force);
}

export async function flush(): Promise<void> {
  await defaultTracer.flush();
}

export async function shutdown(): Promise<void> {
  await defaultTracer.shutdown();
}
