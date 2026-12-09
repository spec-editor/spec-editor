"use client";

/**
 * views/element/ElementRuntimeText.tsx — run × text of a selected element:
 * the log of operation events of the element and its descendants
 * (`query_runtime`), with the window's counts per kind and a role's queue. No plan/tasks, verify results, open
 * questions or awaited deploy (those are the design × text card), and never
 * the global Inbox. Loading, timeout, error and the explanatory empty state are the
 * view card's own.
 *
 * @implements COM-510
 * @implements WID-079
 * @implements WID-101 — the event log is the RunTextLog widget.
 * @implements CON-046 — shows the events from the `at` time of a bin click.
 */
import { RunTextLog } from "./RunTextLog";
import { ViewCard, type ElementViewResult, type ViewMedia, type ViewTime } from "@/components/ViewCard";

interface RuntimeSummary {
  event_count?: number;
  kind_counts?: Record<string, number>;
  queue?: { task_id: string }[];
}

/** @implements REQ-402 — event times belong only to the formatted log lines. */
function SummaryText({ elementId, data }: { elementId: string; data: RuntimeSummary }) {
  const counts = Object.entries(data.kind_counts ?? {});
  return (
    <div className="element-runtime-text-body" data-spec-id="WID-079">
      <h3>{elementId}</h3>
      <p data-testid="runtime-event-count">{data.event_count ?? 0}</p>
      <ul data-testid="runtime-kind-counts">
        {counts.map(([kind, n]) => (
          <li key={kind}>
            {kind}: {n}
          </li>
        ))}
      </ul>
      {data.queue && (
        <ul data-testid="runtime-queue">
          {data.queue.map((q) => (
            <li key={q.task_id}>{q.task_id}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function ElementRuntimeText({
  elementId,
  window,
  onSelectView,
}: {
  elementId: string;
  window: string;
  onSelectView?: (time: ViewTime, media: ViewMedia) => void;
}) {
  const at = typeof globalThis.window === "undefined" ? null : new URLSearchParams(globalThis.window.location.search).get("at");
  return (
    <div className="element-runtime-text" data-spec-id="WID-079" data-testid="element-runtime-text">
      <ViewCard elementId={elementId} time="run-time" media="text" window={window} onSelectView={onSelectView}>
        {(data: ElementViewResult) => <SummaryText elementId={elementId} data={data as RuntimeSummary} />}
      </ViewCard>
      {/* WID-101 has its own source and error state. A summary read must not
          prevent the event log or its logging controls from mounting. */}
      <RunTextLog elementId={elementId} since={at} />
    </div>
  );
}
