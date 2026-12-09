"use client";

/**
 * @implements WID-117
 * @implements WID-140
 * @implements WID-041
 * @implements CON-212
 *
 * The details of one clicked run capsule, shown inside the pinned details
 * panel: its log (the run's journal events in order), the elements it
 * changed, its cost and the model(s) it called. Read from the journal with
 * `journal_query {run_id}` when the capsule is clicked; a running run's new
 * events are appended and the facts update in place.
 */
import { useState } from "react";
import { ElementTicker } from "@/components/ElementTicker";
import { formatCost, useRunDetails, useRunTranscript } from "./agentsTimelineData";
import { useModelFormatter } from "./modelFormatter";
import { uiText } from "@/config/uiPresentation";
import { formatClock } from "./timeZone";
import { parseTranscript, type TranscriptRecord } from "./transcriptParser";

type RunTab = "summary" | "log" | "prompt";
const TABS: Array<[RunTab, string]> = [
  ["summary", uiText("timelineRunTabSummary")],
  ["log", uiText("timelineRunTabLog")],
  ["prompt", uiText("timelineRunTabPrompt")],
];

/** @implements CON-113 */
function promptOf(records: TranscriptRecord[]): { system: string; user: string } {
  let system = "";
  let user = "";
  for (const rec of records as Array<Record<string, any>>) {
    const prompt = rec.prompt ?? {};
    system ||= rec["prompt.system"] ?? prompt.system ?? "";
    user ||= rec["prompt.user"] ?? prompt.user ?? "";
  }
  return { system, user };
}

/** @implements CON-113 */
function PromptTab({ records }: { records: TranscriptRecord[] }) {
  const { system, user } = promptOf(records);
  const [query, setQuery] = useState("");
  const text = `${system}\n\n${user}`;
  const hits = query ? text.split(query).length - 1 : 0;
  const shown = (s: string) =>
    query && s.includes(query)
      ? s.split(query).flatMap((part, i) => (i ? [<mark key={i}>{query}</mark>, part] : [part]))
      : s;
  return (
    <div data-testid="run-prompt">
      <input
        type="search"
        placeholder="Search prompt"
        aria-label="Search prompt"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      <span data-testid="run-prompt-hits">{query ? `${hits} found` : ""}</span>
      <button type="button" onClick={() => void navigator.clipboard?.writeText(text)}>
        Copy
      </button>
      <h4>System prompt</h4>
      <pre data-testid="run-prompt-system" style={{ fontFamily: "monospace", whiteSpace: "pre-wrap" }}>
        {shown(system)}
      </pre>
      <h4>User prompt</h4>
      <pre data-testid="run-prompt-user" style={{ fontFamily: "monospace", whiteSpace: "pre-wrap" }}>
        {shown(user)}
      </pre>
    </div>
  );
}

/** @implements CON-113 */
function FullLogTab({ records }: { records: TranscriptRecord[] }) {
  const rows = parseTranscript(records);
  if (!rows.length) return <div>—</div>;
  return (
    <ol data-testid="run-full-log">
      {rows.map((row, i) => (
        <li key={i} data-kind={row.kind}>
          <time>{row.ts ?? ""}</time> <pre style={{ display: "inline", whiteSpace: "pre-wrap" }}>{row.text}</pre>
          {row.truncation && (
            <em data-testid="truncation-marker">
              {" "}
              [truncated {row.truncation.field}
              {row.truncation.originalBytes != null ? `, was ${row.truncation.originalBytes} bytes` : ""}]
            </em>
          )}
        </li>
      ))}
    </ol>
  );
}

/** What the clicked capsule already knows: the header and key facts. */
export interface TimelineRunHeader {
  role?: string;
  team?: string;
  task: string;
  start?: number;
  end?: number;
  duration?: string;
  outcome?: string;
  model?: string;
  cost?: string;
  /** The subagents' share of the cost, added to the run's own live cost. */
  subagentCost?: number;
  elementIds: string[];
}

/** Local-time «date time» of a ms epoch. */
function localWhen(time: number): string {
  return `${new Date(time).toLocaleDateString()} ${formatClock(time, false)}`;
}

/** @implements WID-041 — header and key facts, in the element card's style. */
function RunHeaderBlock({ runId, header, formatModel, onOpenElement }: {
  runId: string;
  header: TimelineRunHeader;
  formatModel: (model: string) => string;
  onOpenElement?: (id: string) => void;
}) {
  const facts: Array<[string, string | undefined]> = [
    [uiText("timelineRunStart"), header.start === undefined ? undefined : localWhen(header.start)],
    [uiText("timelineRunEnd"), header.end === undefined ? undefined : localWhen(header.end)],
    [uiText("timelineDetailDuration"), header.duration],
    [uiText("timelineDetailOutcome"), header.outcome],
    [uiText("timelineDetailModel"), header.model ? formatModel(header.model) : undefined],
    [uiText("timelineDetailCost"), header.cost],
  ];
  return (
    <>
      <header className="timeline-run-details-header" data-section="header">
        <dl>
          {([
            [uiText("timelineDetailRole"), header.role],
            [uiText("timelineRunTeam"), header.team],
            [uiText("timelineRunId"), runId],
            [uiText("timelineRunTask"), header.task],
          ] as Array<[string, string | undefined]>).map(([label, value]) =>
            value ? (
              <div key={label} className="timeline-run-details-fact">
                <dt>{label}</dt>
                <dd>{value}</dd>
              </div>
            ) : null,
          )}
        </dl>
        <div className="timeline-run-details-tickers">
          {header.elementIds.map((id) => (
            <ElementTicker key={id} id={id} onSelect={(i) => onOpenElement?.(i)} />
          ))}
        </div>
      </header>
      <section className="timeline-run-details-section" data-section="facts" aria-label={uiText("timelineRunKeyFacts")}>
        <dl>
          {facts.map(([label, value]) =>
            value ? (
              <div key={label} className="timeline-run-details-fact">
                <dt>{label}</dt>
                <dd>{value}</dd>
              </div>
            ) : null,
          )}
        </dl>
      </section>
    </>
  );
}

export interface TimelineRunDetailsProps {
  runId: string;
  header?: TimelineRunHeader;
  /** Opens a changed element in the right panel. */
  onOpenElement?: (id: string) => void;
}

export function TimelineRunDetails({ runId, header, onOpenElement }: TimelineRunDetailsProps) {
  const formatModel = useModelFormatter();
  const { details, error } = useRunDetails(runId, formatModel);
  const [tab, setTab] = useState<RunTab>("summary");
  const transcript = useRunTranscript(runId, tab !== "summary");
  const liveCost = details ? details.cost + (header?.subagentCost ?? 0) : 0;
  return (
    <div className="timeline-run-details" data-spec-id="WID-117" data-run-id={runId}>
      {error ? (
        <div className="timeline-run-details-error">{error}</div>
      ) : !details ? (
        <div className="timeline-run-details-loading">{uiText("timelineRunLoading")}</div>
      ) : (
        <>
          {header && (
            <RunHeaderBlock
              runId={runId}
              header={{
                ...header,
                model: details.latestModel ?? header.model,
                cost: liveCost > 0 ? formatCost(liveCost) : header.cost,
              }}
              formatModel={formatModel}
              onOpenElement={onOpenElement}
            />
          )}
          <div role="tablist">
            {TABS.map(([id, label]) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={tab === id}
                data-tab={id}
                onClick={() => setTab(id)}
              >
                {label}
              </button>
            ))}
          </div>
          {tab !== "summary" ? (
            transcript.error ? (
              <div className="timeline-run-details-error">{transcript.error}</div>
            ) : !transcript.records ? (
              <div className="timeline-run-details-loading">Loading transcript…</div>
            ) : tab === "log" ? (
              <FullLogTab records={transcript.records} />
            ) : (
              <PromptTab records={transcript.records} />
            )
          ) : (
          <>
          <section className="timeline-run-details-section" data-section="model">
            <h4>{uiText("timelineDetailModel")}</h4>
            <div>{details.models.length ? details.models.map(formatModel).join(", ") : "—"}</div>
          </section>
          <section className="timeline-run-details-section" data-section="cost">
            <h4>{uiText("timelineDetailCost")}</h4>
            <div>{formatCost(details.cost)}</div>
          </section>
          <section className="timeline-run-details-section" data-section="changes">
            <h4>{uiText("timelineRunChanges")} ({details.changes.length})</h4>
            {details.changes.length ? (
              <div className="timeline-run-details-changes">
                {details.changes.map((id) => (
                  <ElementTicker key={id} id={id} onSelect={(i) => onOpenElement?.(i)} />
                ))}
              </div>
            ) : (
              <div>—</div>
            )}
          </section>
          <section className="timeline-run-details-section" data-section="log">
            <h4>{uiText("timelineRunLogHeading")}</h4>
            {/* One node per line: appended lines leave the shown ones untouched. */}
            <pre className="timeline-run-details-log" data-spec-id="CON-212">
              {details.log.map((line, i) => (
                <span key={i}>{i ? `\n${line}` : line}</span>
              ))}
            </pre>
          </section>
          </>
          )}
        </>
      )}
    </div>
  );
}
