"use client";

/**
 * views/inbox/DutySummaryPanel.tsx — the Inbox screen's duty summary panel:
 * the owner picks an interval (start/end) and the panel renders the
 * server's own assembly of it, off the read-only `duty_summary_get` MCP
 * tool (COM-356). It renders exactly
 * the payload it gets back — the fixed section order, every row's marker,
 * a section with no rows shown empty rather than omitted, and the whole
 * summary's own no-events marker when the interval holds nothing — never
 * counting or filtering anything itself.
 *
 * The Ops screen shows the same panel, so the two surfaces can never
 * show a different summary for the same interval.
 *
 * `duty_summary_get` is a plugin tool — absent on an OSS-only server,
 * this panel shows nothing rather than an error (mirrors how the rest of
 * this shell treats an optional plugin tool).
 *
 * The default range is the last 24 hours ending now, formatted in the
 * viewer's local time; on submit each local time is sent as a UTC instant.
 *
 * @implements COM-356
 * @implements COM-1924
 */
import { useCallback, useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { LoadingState, ErrorBanner, Button, DateTimeInput } from "@/components/ui";
import { uiText } from "@/config/uiPresentation";
import { OperatorDutyKpis, StallKpis } from "../kpi/KpiViews";

interface DutySourceRef {
  journal_seq: number;
  kind: string;
  ts: string;
  run_id: string;
  agent: string;
  elements: string[];
}

interface DutyRow {
  kind: string;
  at: string;
  title: string;
  recognised_by: string;
  activity: string;
  account_id: string;
  limit_event: string;
  origin: string;
  target: string;
  outcome: string;
  ref: DutySourceRef;
}

interface DutySection {
  id: string;
  title: string;
  rows: DutyRow[];
  marker: string;
  empty: boolean;
}

interface DutyIdleWork {
  oldest_element_id: string;
  oldest_age_seconds: number;
  violations: number;
  manager_errors_last_hour: number;
}

interface DutySummaryPayload {
  idle_work?: DutyIdleWork;
  since: string;
  until: string;
  sections: DutySection[];
  marker: string;
  no_events: boolean;
}

function isoLocalNow(offsetHours = 0): string {
  const d = new Date(Date.now() - offsetHours * 3_600_000);
  d.setSeconds(0, 0);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function DutySummaryPanel() {
  const mcp = useMcp();
  const [since, setSince] = useState(() => isoLocalNow(24));
  const [until, setUntil] = useState(() => isoLocalNow(0));
  const [summary, setSummary] = useState<DutySummaryPayload | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [available, setAvailable] = useState(true);

  useEffect(() => {
    let cancelled = false;
    void mcp
      .listTools()
      .then((tools) => {
        if (!cancelled) setAvailable(tools.some((t) => t.name === "duty_summary_get"));
      })
      .catch(() => {
        if (!cancelled) setAvailable(false);
      });
    return () => {
      cancelled = true;
    };
  }, [mcp]);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await mcp.callToolJson<DutySummaryPayload>("duty_summary_get", {
        since: new Date(since).toISOString(),
        until: new Date(until).toISOString(),
      });
      setSummary(result);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to load duty summary");
      setSummary(null);
    } finally {
      setLoading(false);
    }
  }, [mcp, since, until]);

  if (!available) return null;

  return (
    <div className="duty-summary-panel" data-spec-id="WID-158" data-testid="duty-summary-panel">
      <div className="duty-summary-header-bar">
        <h3 className="duty-summary-heading">{uiText("dutyTitle")}</h3>
        <OperatorDutyKpis />
        <StallKpis />
      </div>
      <div className="duty-summary-controls">
        <label>
          {uiText("dutyFrom")}
          <DateTimeInput value={since} data-testid="duty-summary-since" onChange={setSince} />
        </label>
        <label>
          {uiText("dutyTo")}
          <DateTimeInput value={until} data-testid="duty-summary-until" onChange={setUntil} />
        </label>
        <Button variant="primary" data-testid="duty-summary-load" onClick={() => void load()}>
          {uiText("dutyShow")}
        </Button>
      </div>

      {loading && (
        <LoadingState
          message={uiText("dutyLoading")}
          source="duty_summary_get"
          onRetry={() => void load()}
        />
      )}
      {error && <ErrorBanner message={error} onRetry={() => void load()} />}

      {summary && !loading && (
        <div data-testid="duty-summary-result">
          {summary.no_events && (
            <div className="duty-summary-no-events" data-testid="duty-summary-no-events">
              {uiText("dutyNoEvents")}
            </div>
          )}
          {summary.sections.map((section) => (
            <div key={section.id} className="duty-summary-section" data-testid={`duty-summary-section-${section.id}`}>
              <h4>{uiText(`dutySection_${section.id}`)}</h4>
              {section.empty ? (
                <div className="duty-summary-section-empty" data-testid={`duty-summary-section-${section.id}-empty`}>
                  {uiText("dutyEmpty")}
                </div>
              ) : (
                <ul>
                  {section.rows.map((row) => (
                    <li key={`${row.ref.journal_seq}-${row.kind}`} data-testid="duty-summary-row">
                      <span>{row.at}</span> — <span>{row.title}</span>
                      {row.recognised_by && <span> · {row.recognised_by}</span>}
                      {row.activity && <span> · {row.activity}</span>}
                      {row.account_id && <span> · {row.account_id}</span>}
                      {row.limit_event && <span> · {row.limit_event}</span>}
                      {row.origin && <span> · {row.origin}</span>}
                      <a href={`?view=timeline&seq=${row.ref.journal_seq}`} data-testid="duty-summary-row-ref">
                        [{uiText("dutyJournalRef")} #{row.ref.journal_seq}]
                      </a>
                      {row.ref.elements.map((id) => (
                        <a key={id} href={`?view=inbox&element=${encodeURIComponent(id)}`} data-testid="duty-summary-row-element">
                          {" "}[{id}]
                        </a>
                      ))}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          ))}
          {summary.idle_work && (
            <div className="duty-summary-section" data-testid="duty-summary-section-idle_work">
              <h4>{uiText("dutySection_idle_work")}</h4>
              <ul>
                <li data-testid="duty-idle-oldest">
                  {uiText("dutyIdleOldest")}: {summary.idle_work.oldest_element_id || "—"} ({summary.idle_work.oldest_age_seconds} s)
                </li>
                <li data-testid="duty-idle-violations">
                  {uiText("dutyIdleViolations")}: {summary.idle_work.violations}
                </li>
                <li data-testid="duty-idle-errors">
                  {uiText("dutyIdleManagerErrors")}: {summary.idle_work.manager_errors_last_hour}
                </li>
              </ul>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
