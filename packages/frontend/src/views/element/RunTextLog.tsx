"use client";

/**
 * views/element/RunTextLog.tsx — run × text log: one line per operation event
 * (time, level, element, event name, message) of the selected element with its
 * descendants, or of the whole system. Terminal-style: the newest line is at the
 * bottom and the view follows it; scrolling to the top loads the older page via
 * the `query_runtime` cursor.
 *
 * @implements WID-101
 * @implements COM-014 — log controls, buttons and states use shared report styles.
 * @implements CON-057 — level, event, element id and signature filters, sent with every query_runtime page.
 * @implements CON-056 — heartbeat toggle (off by default): exclusion list and 200-event page while off.
 * @implements CON-048 — logging switch (`set_trace` with ttl for debug/trace) and the effective level with its origin (`get_trace`).
 * @implements CON-074 — a failed or error-answered query_runtime shows an error state (migration hint for a schema mismatch), never the empty message.
 * @implements CON-091 — the event name links to path:line of the operation's decorated function (code_bindings), like the Code section rows.
 * @implements CON-156 — consecutive identical lines collapse into one with a count and expandable times; the element column shows the element title.
 * @implements REQ-401 — the event's code link points to production code, never a test file; without one the line shows no link.
 * @implements CON-049 — empty window: says so and shows the effective level; a failed query_runtime shows an error state instead.
 */
import { CopyLabel } from "@/components/AppBar/CopyLabel";
import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { getProjectPath } from "@/mcp/McpClient";
import { uiText } from "@/config/uiPresentation";

const HOST = "local";
const LEVELS = ["error", "warn", "info", "debug", "trace"] as const;
const TTL_LEVELS = new Set(["debug", "trace"]);
const TTL_SECONDS = 3600;
const PAGE = 200;
// Past the screen's load window, so the load reads query_runtime once (REQ-099).
const POLL_MS = 5000;
const HEARTBEATS = ["agent/heartbeat", "engine/heartbeat", "loop/heartbeat"];

interface LogEvent {
  seq: number;
  ts: string;
  level?: string;
  element_id?: string;
  operation?: string;
  outcome?: string;
  message?: string;
}

interface TraceInfo {
  level?: string;
  origin?: string;
  inherited_from?: string;
}

interface Page {
  events?: LogEvent[];
  next_cursor?: number | null;
  error?: string;
  detail?: string;
}

/** A query_runtime answer {error, detail} is an error, not an empty page. */
function failure(r: Page): string | null {
  return r.error ? [r.error, r.detail].filter(Boolean).join(": ") : null;
}

const pad = (n: number) => String(n).padStart(2, "0");
const localDay = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const localTime = (d: Date) => `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;

function originText(t: TraceInfo | null): string {
  if (!t) return "";
  const o = t.origin ?? "";
  if (o.startsWith("inherited") || t.inherited_from) {
    const from = t.inherited_from ?? o.replace(/^inherited( from)?:?\s*/, "");
    return from ? `inherited from ${from}` : "inherited";
  }
  return o === "own" ? "own" : o;
}

/** Error-state text: a schema mismatch gets the migration hint with the detail. */
function errorText(message: string): string {
  const m = /no such column[^\n]*|schema[^\n]*/i.exec(message);
  return m ? uiText("runLogStoreMigration", { detail: m[0] }) : uiText("runLogStoreError", { detail: message });
}

interface Site {
  path: string;
  line: number;
}

/** A test file: under a tests/__tests__/e2e directory, test_*.py, *_test.py or *.test|spec.[jt]s(x). */
function isTestPath(path: string): boolean {
  return /(^|\/)(tests?|__tests__|e2e)\//.test(path) || /(^|\/)test_[^/]*\.py$|_test\.py$|\.(test|spec)\.[jt]sx?$/.test(path);
}

/** First production code binding of each element id seen in the log (code_bindings, never a repo scan). */
function useOperationSites(ids: string[]): Record<string, Site | null> {
  const mcp = useMcp();
  const [sites, setSites] = useState<Record<string, Site | null>>({});
  const asked = useRef(new Set<string>());
  const key = ids.join("|");
  useEffect(() => {
    // @implements REQ-394 — one code_bindings call for every id not yet asked, never one per id.
    const fresh = (key ? key.split("|") : []).filter((id) => !asked.current.has(id));
    if (!fresh.length) return;
    fresh.forEach((id) => asked.current.add(id));
    mcp
      .callToolJson<{ by_element?: Record<string, { bindings?: Site[] }> }>("code_bindings", { element_ids: fresh })
      .then((r) => setSites((s) => ({ ...s, ...Object.fromEntries(fresh.map((id) => [id, r.by_element?.[id]?.bindings?.find((b) => !isTestPath(b.path)) ?? null])) })))
      .catch(() => setSites((s) => ({ ...s, ...Object.fromEntries(fresh.map((id) => [id, null])) })));
  }, [mcp, key]);
  return sites;
}

/** First read_element title of each element id seen in the log. */
function useElementTitles(ids: string[]): Record<string, string> {
  const mcp = useMcp();
  const [titles, setTitles] = useState<Record<string, string>>({});
  const asked = useRef(new Set<string>());
  const key = ids.join("|");
  useEffect(() => {
    for (const id of key ? key.split("|") : []) {
      if (asked.current.has(id)) continue;
      asked.current.add(id);
      mcp
        .callToolJson<{ title?: string }>("read_element", { element_id: id })
        .then((r) => r.title && setTitles((t) => ({ ...t, [id]: r.title! })))
        .catch(() => undefined);
    }
  }, [mcp, key]);
  return titles;
}

/** Consecutive events with the same element, event name, level and message form one group. */
function collapse(events: LogEvent[]): LogEvent[][] {
  const groups: LogEvent[][] = [];
  for (const e of events) {
    const last = groups[groups.length - 1]?.[0];
    if (last && last.element_id === e.element_id && last.operation === e.operation && last.level === e.level && (last.message ?? last.outcome) === (e.message ?? e.outcome)) {
      groups[groups.length - 1].push(e);
    } else groups.push([e]);
  }
  return groups;
}

export function RunTextLog({ elementId, since }: { elementId?: string | null; since?: string | null }) {
  const mcp = useMcp();
  const [events, setEvents] = useState<LogEvent[]>([]);
  const [cursor, setCursor] = useState<number | null>(null);
  const [trace, setTrace] = useState<TraceInfo | null>(null);
  const [readError, setReadError] = useState<string | null>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  const sites = useOperationSites([...new Set(events.map((e) => e.element_id).filter((x): x is string => !!x))].sort());
  const titles = useElementTitles([...new Set(events.map((e) => e.element_id).filter((x): x is string => !!x))].sort());
  const [expanded, setExpanded] = useState<Set<number>>(new Set());
  const groups = collapse(events);
  const root = getProjectPath().replace(/\/$/, "");
  const stick = useRef(true);
  const prevHeight = useRef<number | null>(null);
  // Newest seq seen when the reader scrolled up; events past it are the pill's count.
  const [pausedAt, setPausedAt] = useState<number | null>(null);
  const newCount = pausedAt === null ? 0 : events.filter((e) => e.seq > pausedAt).length;

  // Heartbeats are hidden by default; the toggle brings them back.
  const [showHeartbeats, setShowHeartbeats] = useState(false);

  // Filters are sent with every query_runtime call, so each page (and the cursor page) is filtered.
  const [levelFilter, setLevelFilter] = useState("info");
  const [eventFilter, setEventFilter] = useState("");
  const [elementFilter, setElementFilter] = useState("");
  const [signatureFilter, setSignatureFilter] = useState("");

  const args = useCallback(
    () => ({
      limit: PAGE,
      ...(elementFilter.trim() || elementId ? { element: elementFilter.trim() || elementId } : {}),
      ...(since ? { since } : {}),
      // Read-only operations only ever log at debug, so info+ drops that noise by default.
      level: levelFilter,
      ...(eventFilter.trim() ? { event: eventFilter.trim() } : {}),
      ...(signatureFilter.trim() ? { signature: signatureFilter.trim() } : {}),
      ...(showHeartbeats ? {} : { exclude_events: HEARTBEATS }),
    }),
    [elementId, since, showHeartbeats, levelFilter, eventFilter, elementFilter, signatureFilter],
  );

  // A changed filter starts a fresh window instead of merging with the old one.
  useEffect(() => {
    setEvents([]);
    setCursor(null);
    setPausedAt(null);
    stick.current = true;
  }, [showHeartbeats, levelFilter, eventFilter, elementFilter, signatureFilter]);

  // Newest page; re-polled so events of a newly enabled level appear without a reload.
  // @implements REQ-099 — one query_runtime at load; the next read is scheduled only after
  // the previous one answered, so a slow answer never stacks a second call.
  useEffect(() => {
    let live = true;
    let t: ReturnType<typeof setTimeout> | undefined;
    const next = () => {
      if (live) t = setTimeout(load, POLL_MS);
    };
    const load = (): void =>
      void mcp
        .callToolJson<Page>("query_runtime", args())
        .then((r) => {
          if (!live) return;
          const failed = failure(r);
          if (failed !== null) {
            setReadError(failed);
            return;
          }
          setReadError(null);
          setEvents((old) => {
            const fresh = r.events ?? [];
            const seen = new Set(fresh.map((e) => e.seq));
            const older = old.filter((e) => !seen.has(e.seq) && fresh.length > 0 && e.seq < fresh[0].seq);
            return [...older, ...fresh];
          });
          setCursor((c) => (c === null ? (r.next_cursor ?? null) : c));
        })
        .catch((e: unknown) => {
          if (live) setReadError(e instanceof Error ? e.message : String(e));
        })
        .finally(next);
    load();
    return () => {
      live = false;
      clearTimeout(t);
    };
  }, [mcp, args]);

  const readTrace = useCallback(() => {
    if (!elementId) return Promise.resolve();
    return mcp
      .callToolJson<TraceInfo>("get_trace", { element: elementId, host: HOST })
      .then(setTrace)
      .catch(() => setTrace(null));
  }, [mcp, elementId]);

  useEffect(() => {
    setTrace(null);
    void readTrace();
  }, [readTrace]);

  const setLevel = async (level: string) => {
    if (!elementId) return;
    await mcp.callToolJson("set_trace", {
      element: elementId,
      host: HOST,
      level,
      ...(TTL_LEVELS.has(level) ? { ttl: TTL_SECONDS } : {}),
    });
    await readTrace();
    const r = await mcp.callToolJson<Page>("query_runtime", args());
    const failed = failure(r);
    if (failed !== null) {
      setReadError(failed);
      return;
    }
    setReadError(null);
    setEvents(r.events ?? []);
    setCursor(r.next_cursor ?? null);
  };

  // Keep the newest line in view unless the reader scrolled up; keep position after prepending.
  useEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    if (prevHeight.current !== null) {
      box.scrollTop = box.scrollHeight - prevHeight.current;
      prevHeight.current = null;
    } else if (stick.current) {
      box.scrollTop = box.scrollHeight;
    }
  }, [events]);

  const onScroll = () => {
    const box = boxRef.current;
    if (!box) return;
    stick.current = box.scrollHeight - box.scrollTop - box.clientHeight < 8;
    if (stick.current) setPausedAt(null);
    else setPausedAt((p) => p ?? events.reduce((m, e) => Math.max(m, e.seq), 0));
    if (box.scrollTop === 0 && cursor !== null) {
      const c = cursor;
      setCursor(null);
      prevHeight.current = box.scrollHeight;
      mcp
        .callToolJson<Page>("query_runtime", { ...args(), cursor: c })
        .then((r) => {
          setEvents((old) => {
            const seen = new Set(old.map((e) => e.seq));
            return [...(r.events ?? []).filter((e) => !seen.has(e.seq)), ...old];
          });
          setCursor(r.next_cursor ?? null);
        })
        .catch(() => {
          prevHeight.current = null;
          setCursor(c);
        });
    }
  };

  const jumpToBottom = () => {
    const box = boxRef.current;
    stick.current = true;
    setPausedAt(null);
    if (box) box.scrollTop = box.scrollHeight;
  };

  return (
    <div className="run-text-log themed-panel" data-spec-id="WID-101" data-testid="run-text-log">
      <CopyLabel />
      {elementId && (
        <div className="report-controls" data-spec-id="CON-048" data-testid="run-text-log-switch">
          <label>
            logging:{" "}
            <select
              data-testid="run-text-log-level"
              value={trace?.level ?? ""}
              onChange={(e) => void setLevel(e.target.value)}
            >
              {!trace?.level && <option value="" />}
              {LEVELS.map((l) => (
                <option key={l} value={l}>
                  {l}
                </option>
              ))}
            </select>
          </label>
          {trace?.level && (
            <span data-testid="run-text-log-effective">
              effective level: {trace.level} ({originText(trace)})
            </span>
          )}
        </div>
      )}
      <div className="report-controls">
        <label>
          <input
            type="checkbox"
            data-testid="run-text-log-heartbeats"
            checked={showHeartbeats}
            onChange={(e) => setShowHeartbeats(e.target.checked)}
          />{" "}
          heartbeats
        </label>
      </div>
      <div className="report-controls" data-testid="run-text-log-filters">
        <select data-testid="run-text-log-filter-level" value={levelFilter} onChange={(e) => setLevelFilter(e.target.value)}>
          {LEVELS.map((l) => (
            <option key={l} value={l}>
              {l}
            </option>
          ))}
        </select>{" "}
        <input data-testid="run-text-log-filter-event" placeholder="event" value={eventFilter} onChange={(e) => setEventFilter(e.target.value)} />{" "}
        <input data-testid="run-text-log-filter-element" placeholder="element id" value={elementFilter} onChange={(e) => setElementFilter(e.target.value)} />{" "}
        <input data-testid="run-text-log-filter-signature" placeholder="signature" value={signatureFilter} onChange={(e) => setSignatureFilter(e.target.value)} />
      </div>
      <div style={{ position: "relative" }}>
      <div ref={boxRef} onScroll={onScroll} data-testid="run-text-log-lines" style={{ maxHeight: 400, overflowY: "auto" }}>
        {readError !== null ? (
          <p className="report-error" data-spec-id="CON-074" data-testid="run-text-log-error" role="alert">
            {errorText(readError)}
          </p>
        ) : events.length === 0 ? (
          <p className="report-empty" data-spec-id="CON-049" data-testid="run-text-log-empty">
            No events in the window{trace?.level ? `. Effective level: ${trace.level}` : ""}
          </p>
        ) : (
          <ul style={{ listStyle: "none", margin: 0, padding: 0, fontFamily: "monospace" }}>
            {groups.map((g, i) => {
              const e = g[0];
              const d = new Date(e.ts);
              const day = localDay(d);
              const header = i === 0 || day !== localDay(new Date(groups[i - 1][0].ts));
              const open = expanded.has(e.seq);
              return (
              <Fragment key={e.seq}>
              {header && (
                <li data-testid="run-text-log-date" style={{ opacity: 0.7 }}>
                  {day}
                </li>
              )}
              <li data-testid="run-text-log-line">
                <span data-field="time">{localTime(d)}</span> <span data-field="level">{e.level}</span>{" "}
                <span data-field="element">
                  {e.element_id}
                  {e.element_id && titles[e.element_id] ? ` ${titles[e.element_id]}` : ""}
                </span>{" "}
                <span data-field="event">{e.operation}</span>{" "}
                {e.element_id && sites[e.element_id] && (
                  <a data-testid="run-text-log-site" href={`vscode://file/${root}/${sites[e.element_id]!.path}:${sites[e.element_id]!.line}`}>
                    {sites[e.element_id]!.path}:{sites[e.element_id]!.line}
                  </a>
                )}{" "}
                <span data-field="message">{e.message ?? e.outcome ?? ""}</span>
                {g.length > 1 && (
                  <>
                    {" "}
                    <button
                      type="button"
                      className="report-button report-count"
                      data-testid="run-text-log-count"
                      aria-expanded={open}
                      onClick={() =>
                        setExpanded((x) => {
                          const n = new Set(x);
                          if (!n.delete(e.seq)) n.add(e.seq);
                          return n;
                        })
                      }
                    >
                      ×{g.length}
                    </button>
                    {open && (
                      <>
                        {" "}
                        <span data-testid="run-text-log-times">{g.map((x) => localTime(new Date(x.ts))).join(" ")}</span>
                      </>
                    )}
                  </>
                )}
              </li>
              </Fragment>
              );
            })}
          </ul>
        )}
      </div>
      {newCount > 0 && (
        <button
          type="button"
          className="report-button"
          data-testid="run-text-log-pill"
          onClick={jumpToBottom}
          style={{ position: "absolute", bottom: 8, right: 16 }}
        >
          {newCount} new events
        </button>
      )}
      </div>
    </div>
  );
}
