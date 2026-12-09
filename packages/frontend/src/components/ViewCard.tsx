"use client";

/**
 * A view card: a ready element aggregate (`load_card`),
 * fetched with one MCP call and refreshed only when its own element is
 * mentioned in an SSE journal event.
 *
 * @implements COM-515
 * @implements COM-516
 * @implements COM-510
 * @implements WID-080
 * @implements CON-055
 * @implements CON-152 — a slow or failed read keeps the last aggregate with
 * its update time, is repeated by itself until the fresh answer replaces it,
 * and the card shows ONE message (`screen-read-message`); its sections carry
 * no error or Retry of their own.
 *
 * - One call per design card: `load_card(element_id, window)`
 *   returns the card's whole aggregate — no per-card scan of the journal.
 * - Timeout and error are per card (the request deadline and `error`
 *   local to this instance): a card whose source didn't answer shows that
 *   in itself, without blocking sibling cards, which load independently.
 * - SSE-driven refresh is scoped to this card's `elementId` and coalesced
 *   into a 500ms window via `elementUpdateChannel`, so a burst of events
 *   causes at most one reload per window instead of one per event. The
 *   reload starts on the notification; only its publication waits for 500ms
 *   after the previous one, so the gate never adds to the request latency.
 */
import { memo, useCallback, useEffect, useRef, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { elementUpdateChannel } from "@/mcp/elementUpdateChannel";
import { uiText } from "@/config/uiPresentation";
import { LoadingState, EmptyState } from "@/components/ui";

export type ViewTime = "design-time" | "run-time";
export type ViewMedia = "text" | "image" | "dynamic";

export interface ElementViewResult {
  available?: boolean;
  part_errors?: Record<string, string>;
  reason?: string;
  /** Combinations of the same element that do have data. */
  available_combinations?: { time: ViewTime; media: ViewMedia }[];
  [key: string]: unknown;
}

/** COM-515: a source must answer or fail within the card's 3 s ceiling. */
export const CARD_TIMEOUT_MS = 3000;

/** CON-152: pause before a failed read is repeated by itself. */
export const CARD_RETRY_MS = 3000;

/** The `error_code` of a tool answer the server returned as an error, if it carries one. */
function errorCodeOf(message: string): unknown {
  try {
    return (JSON.parse(message) as { error_code?: unknown } | null)?.error_code;
  } catch {
    return undefined;
  }
}

export interface ViewCardProps {
  elementId: string;
  time?: ViewTime;
  media?: ViewMedia;
  window?: string;
  className?: string;
  /** Renders the loaded aggregate; omitted, the card lists its fields. `reload` re-reads it. */
  children?: (data: ElementViewResult, reload: () => void) => React.ReactNode;
  /** Renders the card while its aggregate is pending or failed, so each of its
   * sections shows that itself; omitted, the card shows one loader or error. */
  pending?: (state: { loading: boolean; error: string | null; retry: () => void }) => React.ReactNode;
  /** Opens another combination of this element (empty-state links). */
  onSelectView?: (time: ViewTime, media: ViewMedia) => void;
}

export const ViewCard = memo(function ViewCard(props: ViewCardProps) {
  // An aggregate, its deadline and its errors belong to this exact request.
  // Reset before rendering a different element/window/view, so its body never
  // receives the previous aggregate while waiting for the load effect.
  const identity = JSON.stringify([
    props.elementId, props.time ?? "design-time", props.media ?? "text", props.window ?? "24h",
  ]);
  return <ViewCardRequest key={identity} {...props} />;
});

function ViewCardRequest({
  elementId,
  time = "design-time",
  media = "text",
  window: viewWindow = "24h",
  className,
  children,
  pending,
  onSelectView,
}: ViewCardProps) {
  const mcp = useMcp();
  const [data, setData] = useState<ElementViewResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [notFound, setNotFound] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<number | null>(null);
  const [failures, setFailures] = useState(0);

  // Only the latest request may settle the card: a retry after the timeout
  // must not be overwritten by the abandoned first call answering late.
  const seq = useRef(0);
  const requestTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const requestController = useRef<AbortController | null>(null);
  const inFlight = useRef(false);
  const dirty = useRef(false);
  const lastPublish = useRef(-Infinity);
  const publishTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const source = "load_card";

  const load = useCallback((background = false) => {
    if (publishTimer.current) clearTimeout(publishTimer.current);
    publishTimer.current = null;
    if (requestTimer.current) clearTimeout(requestTimer.current);
    dirty.current = false;
    inFlight.current = true;
    const mine = ++seq.current;
    requestController.current?.abort();
    const controller = new AbortController();
    requestController.current = controller;
    // Background requests leave both the body and an existing error untouched
    // until publication, including cards whose very first read failed.
    // @implements WID-080 -- retries retain the aggregate and the one error
    // until a fresh answer arrives; only the updating state changes.
    if (!background) {
      setLoading(true);
    }
    // @implements COM-515 -- a background result is published at most every
    // 500 ms (two redraws per second). The read starts at once and only its
    // publication waits, so the gate overlaps the request instead of adding
    // to it and the card keeps pace with the channel's flushes. Every outcome
    // is published, but an event received during the request or the wait
    // still needs a trailing read, including a timeout or absence.
    let done = false;
    const publish = (apply: () => void) => {
      if (done || mine !== seq.current) return;
      done = true;
      if (requestTimer.current) clearTimeout(requestTimer.current);
      const show = () => {
        publishTimer.current = null;
        if (mine !== seq.current) return;
        apply();
        inFlight.current = false;
        lastPublish.current = Date.now();
        if (dirty.current) load(true);
      };
      const delay = background ? lastPublish.current + 500 - Date.now() : 0;
      if (delay > 0) publishTimer.current = setTimeout(show, delay);
      else show();
    };
    // CON-152: a failed read leaves the last data on screen.
    const fail = (message: string) => publish(() => {
      setNotFound(false);
      setError(`${source}(${elementId}): ${message}`);
      setLoading(false);
      setFailures((n) => n + 1);
    });
    const absent = () => publish(() => {
      setNotFound(true);
      setData(null);
      setUpdatedAt(null);
      setError(null);
      setLoading(false);
    });
    requestTimer.current = setTimeout(() => {
      fail(uiText("loadingTimeoutBody", { source: `${source}(${elementId})`, seconds: CARD_TIMEOUT_MS / 1000 }));
      controller.abort();
    }, CARD_TIMEOUT_MS);
    mcp
      .callToolJson<ElementViewResult>(source, {
        element_id: elementId,
        ...(time !== "design-time" || media !== "text" ? { time, media } : {}),
        window: viewWindow,
      // The open view waits on this aggregate: it must not queue for a
      // connection behind slower widget reads (REQ-048).
      }, { signal: controller.signal, priority: "high" })
      .then((r) => {
        // @implements STE-060 — resolve absence before rendering section errors,
        // including when a refresh discovers that the element was removed.
        if (r.error_code === "element_not_found") {
          absent();
          return;
        }
        if (typeof r.error === "string") {
          fail(r.error);
          return;
        }
        // An event received during this request needs one trailing read. Keep
        // it local: broadcasting again can start a feedback loop between cards
        // for the same element with different windows/response times.
        publish(() => {
          setNotFound(false);
          setData(r);
          setUpdatedAt(Date.now());
          setFailures(0);
          setError(null);
          setLoading(false);
        });
      })
      .catch((e: unknown) => {
        const message = e instanceof Error ? e.message : uiText("viewCardFailed");
        // @implements STE-060 — the server flags the absence answer as an error
        // (COM-1047); it is still absence, not a failed read.
        if (errorCodeOf(message) === "element_not_found") absent();
        else fail(message);
      });
  }, [mcp, elementId, time, media, viewWindow, source]);
  const retry = useCallback(() => load(), [load]);

  // @implements CON-152 — retry by itself until the fresh answer replaces the stale data.
  useEffect(() => {
    if (!error || loading) return;
    const t = setTimeout(() => load(), CARD_RETRY_MS);
    return () => clearTimeout(t);
  }, [error, failures, loading, load]);

  useEffect(() => {
    setData(null);
    setUpdatedAt(null);
    setNotFound(false);
    lastPublish.current = -Infinity;
    load();
    return () => {
      ++seq.current;
      requestController.current?.abort();
      if (requestTimer.current) clearTimeout(requestTimer.current);
      if (publishTimer.current) clearTimeout(publishTimer.current);
      publishTimer.current = null;
      inFlight.current = false;
      dirty.current = false;
    };
  }, [load]);

  useEffect(() => {
    return elementUpdateChannel.subscribe(elementId, () => {
      if (inFlight.current) dirty.current = true;
      else load(true);
    });
  }, [elementId, load]);

  if (notFound) {
    return (
      <div className={`view-card ${className || ""}`} data-spec-id="WID-080" data-view-card-id="WID-080" data-element-id={elementId} data-view-card-state="not-found">
        <EmptyState message={`Element ${elementId} not found.`} />
      </div>
    );
  }

  return (
    <div
      className={`view-card ${className || ""}`}
      data-view-card-id="WID-080"
      data-spec-id="WID-080"
      data-element-id={elementId}
      data-view-card-state={loading && data ? "updating" : error ? (data ? "stale" : "error") : loading && !data ? "loading" : data?.available === false ? "unavailable" : "ready"}
      aria-busy={loading}
    >
      {!pending && loading && !data && !error && <LoadingState source={`${source}(${elementId})`} timeoutMs={0} />}
      {data && (loading || error) && (
        <div className="view-card-updating hint" role="status">{uiText("viewCardUpdating")}</div>
      )}
      {error && (
        <div className="error-state" role="alert" data-testid="screen-read-message" data-spec-id="CON-152">
          <p>⚠️ {error}</p>
          <p className="hint">{uiText("viewCardAttempts", { count: failures })}</p>
          {updatedAt !== null && (
            <p className="hint" data-testid="screen-read-updated-at">
              {uiText("staleDataUpdatedAt", { time: new Date(updatedAt).toLocaleTimeString() })}
            </p>
          )}
          <button className="toolbar-btn" onClick={retry}>{uiText("retry")}</button>
        </div>
      )}
      {data?.part_errors && Object.keys(data.part_errors).length > 0 && <CardPartFailures errors={data.part_errors} />}
      {/* @implements WID-118 -- the pending and the loaded card share one slot, so the
          card is not remounted when its aggregate arrives: a header menu opened while
          pending (e.g. «Export → User manual») stays open. */}
      {pending && !data ? (
        pending({ loading, error, retry })
      ) : data && (
        data.available === false ? (
          <div className="view-card-unavailable empty-state" data-testid="view-card-unavailable" data-spec-id="CON-126">
            <p>{data.reason || uiText("viewCardNoReason")}</p>
          </div>
        ) : (
          children?.(data, retry) ?? <DefaultCardBody elementId={elementId} data={data} />
        )
      )}
    </div>
  );
}

/** @implements REQ-400 — a failed part is named alongside the loaded card. */
function CardPartFailures({ errors }: { errors: Record<string, string> }) {
  return (
    <div data-spec-id="CON-020" data-testid="card-part-failures" role="status">
      {Object.entries(errors).map(([part, message]) => (
        <p key={part}>Unable to load {part}: {message}</p>
      ))}
    </div>
  );
}

function DefaultCardBody({ elementId, data }: { elementId: string; data: ElementViewResult }) {
  // Unknown payload fields never render as `key: JSON` lines — only inside a collapsed disclosure.
  return (
    <div className="view-card-body">
      <div className="view-card-title">{elementId}</div>
      <details data-testid="view-card-raw">
        <summary>{uiText("cardRaw")}</summary>
        <pre style={{ whiteSpace: "pre-wrap" }}>{JSON.stringify(data, null, 2)}</pre>
      </details>
    </div>
  );
}
