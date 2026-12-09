/**
 * SSE (Server-Sent Events) hook for real-time updates from MCP server.
 *
 * Subscribes to /events endpoint and calls callbacks for:
 * - element_updated
 * - project_switched
 * - diagram_generated
 * - journal_event
 *
 * Skipped in VSCode WebView mode (postMessage bridge is used instead).
 *
 * @implements DSC-024
 * @implements STE-032
 */

import { useEffect, useRef } from "react";
import { getSseUrl } from "@/mcp/McpClient";

/**
 * A republished journal event (see src/mcp/sse_journal.py's
 * `JournalSseBridge`) — one entry per event appended to the project's
 * append-only journal, not just the ones with bespoke SSE handling
 * (`element_updated`, `relationship_updated`, ...). `payload` is only a
 * small, generic subset: scalar (string/number/boolean) top-level fields,
 * capped in count, with strings truncated — enough to react to a kind
 * without needing a bespoke handler for it.
 */
export interface JournalSseEvent {
  seq: number;
  kind: string;
  ts: string;
  elements: string[];
  agent?: string | null;
  run_id?: string | null;
  payload?: Record<string, string | number | boolean>;
}

export interface SseCallbacks {
  onElementUpdated?: (data: {
    action: string;
    elementId: string;
    aspect: string;
    /** `"journal"` when this event was mirrored from a journal-tailed
     * `element/*` event by `src/mcp/sse_journal.py` (that same event is
     * also delivered via `onJournalEvent`); absent for a direct
     * `write_element`/`delete_element` MCP call. */
    source?: string;
  }) => void;
  onProjectSwitched?: (data: { project: string; prevProject: string }) => void;
  onDiagramGenerated?: (data: { aspect: string; diagram_type: string }) => void;
  /** Every journal event, including ones already covered by a bespoke
   * callback above (e.g. `element_updated`) — see `JournalSseEvent`. */
  onJournalEvent?: (data: JournalSseEvent) => void;
  onConnected?: () => void;
  onError?: (error: Event) => void;
}

/** How long an own write keeps its element's `element_updated` events ignored. */
export const OWN_WRITE_SUPPRESS_MS = 2000;
const ownWrites = new Map<string, number>();

/**
 * Mark `elementId` as just written by this page, so the reload its own
 * `element_updated` event would trigger does not overwrite the optimistic state.
 *
 * @implements COM-1101
 */
export function markOwnWrite(elementId: string): void {
  ownWrites.set(elementId, Date.now() + OWN_WRITE_SUPPRESS_MS);
}

function isOwnWrite(elementId: string): boolean {
  const until = ownWrites.get(elementId);
  if (until === undefined) return false;
  if (Date.now() < until) return true;
  ownWrites.delete(elementId);
  return false;
}

type Subscriber = { current: SseCallbacks };
type SharedStream = { source: EventSource; subscribers: Set<Subscriber> };

/**
 * One EventSource per URL for the whole page (SRC-BUG-919). A browser keeps
 * at most six HTTP/1.1 connections per host, and every SSE stream holds one
 * for good: with one stream per hook caller the page used all six and every
 * later request to the MCP host (the Atlas layout worker, MCP calls) waited
 * forever.
 */
const sharedStreams = new Map<string, SharedStream>();

function streamClosed(source: EventSource): boolean {
  const s = source as EventSource & { closed?: boolean };
  return s.readyState === 2 || s.closed === true;
}

function openSharedStream(url: string): SharedStream {
  const source = new EventSource(url);
  const subscribers = new Set<Subscriber>();
  const each = (call: (callbacks: SseCallbacks) => void) => {
    for (const subscriber of subscribers) call(subscriber.current);
  };
  const onData = (type: string, call: (callbacks: SseCallbacks, data: unknown) => void) => {
    source.addEventListener(type, (event: Event) => {
      const data: unknown = JSON.parse((event as MessageEvent).data);
      each((callbacks) => call(callbacks, data));
    });
  };
  type Arg<K extends keyof SseCallbacks> = Parameters<NonNullable<SseCallbacks[K]>>[0];
  source.addEventListener("connected", () => each((c) => c.onConnected?.()));
  onData("element_updated", (c, data) => {
    const update = data as Arg<"onElementUpdated">;
    // @implements COM-1101 -- an own write is not echoed back for 2 s.
    if (isOwnWrite(update.elementId)) return;
    c.onElementUpdated?.(update);
  });
  onData("project_switched", (c, data) => c.onProjectSwitched?.(data as Arg<"onProjectSwitched">));
  onData("diagram_generated", (c, data) => c.onDiagramGenerated?.(data as Arg<"onDiagramGenerated">));
  onData("journal_event", (c, data) => c.onJournalEvent?.(data as Arg<"onJournalEvent">));
  source.addEventListener("error", (event: Event) => each((c) => c.onError?.(event)));
  return { source, subscribers };
}

function subscribeSse(url: string, subscriber: Subscriber): () => void {
  let stream = sharedStreams.get(url);
  if (!stream || streamClosed(stream.source)) {
    stream = openSharedStream(url);
    sharedStreams.set(url, stream);
  }
  const current = stream;
  current.subscribers.add(subscriber);
  return () => {
    current.subscribers.delete(subscriber);
    if (current.subscribers.size === 0) {
      current.source.close();
      if (sharedStreams.get(url) === current) sharedStreams.delete(url);
    }
  };
}

export function useSseEvents(callbacks: SseCallbacks) {
  const callbacksRef = useRef(callbacks);
  callbacksRef.current = callbacks;

  useEffect(() => {
    // Skip SSE in VSCode WebView — not available through postMessage bridge
    if (
      typeof window !== "undefined" &&
      window.location.protocol === "vscode-webview:"
    ) {
      return;
    }
    return subscribeSse(getSseUrl(), callbacksRef);
  }, []);
}
