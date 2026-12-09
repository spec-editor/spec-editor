"use client";

/**
 * Run-time confirmations of the tab «Trace» of run × image: one row per
 * requirement or element in scope, saying whether a run confirmed it inside
 * the observation window, when, and with a link to that run. Each row shows
 * both signs together: (a) events of the code running, (b) a passed live
 * acceptance. The option-filter keeps rows by sign; a checkbox is offered only
 * when some row depends on it alone, so every offered checkbox changes the
 * rows shown. No design-time bars or coverage table are drawn here.
 *
 * @implements WID-098
 * @implements CON-040
 */
import { useMemo, useState } from "react";
import type { ElementSummary } from "@/graph/types";
import type { RunFact, RunFacts } from "./runFacts";

export type ConfirmationFilter = "events" | "accepted" | "none";

const FILTER_LABEL: Record<ConfirmationFilter, string> = {
  events: "events in window",
  accepted: "acceptance passed (live)",
  none: "not confirmed",
};
const FILTERS: ConfirmationFilter[] = ["events", "accepted", "none"];
const runHref = (runId: string) => `?view=runs&element=${encodeURIComponent(runId)}`;

/** Elements in scope: the selected element's subtree, an aspect's top-level
 * requirements (or top-level elements), or the model's top-level requirements. */
export function confirmationScope(elements: ElementSummary[], selectedId: string | null): ElementSummary[] {
  const byId = new Map(elements.map((e) => [e.id, e]));
  const selected = selectedId ? byId.get(selectedId) : undefined;
  if (selected) {
    const out: ElementSummary[] = [];
    const visit = (e: ElementSummary) => {
      if (out.includes(e)) return;
      out.push(e);
      e.children.forEach((c) => byId.has(c) && visit(byId.get(c)!));
    };
    visit(selected);
    return out;
  }
  const top = elements.filter((e) => !e.parent && (!selectedId || e.aspect === selectedId));
  const reqs = top.filter((e) => e.element_type === "requirement");
  return reqs.length > 0 || !selectedId ? reqs : top;
}

/** A row shows when it carries a kept sign, or carries none and «not confirmed» is kept. */
function rowShown(fact: RunFact | undefined, keep: ReadonlySet<ConfirmationFilter>): boolean {
  const a = !!fact && fact.events > 0;
  const b = !!fact?.acceptedLive;
  if (!a && !b) return keep.has("none");
  return (a && keep.has("events")) || (b && keep.has("accepted"));
}

export function RunConfirmations({
  elements,
  selectedId,
  facts,
  onSelect,
}: {
  elements: ElementSummary[];
  selectedId: string | null;
  facts: RunFacts | null;
  onSelect: (id: string) => void;
}) {
  const [keep, setKeep] = useState<Set<ConfirmationFilter>>(new Set(FILTERS));
  const scope = useMemo(() => confirmationScope(elements, selectedId), [elements, selectedId]);

  const offered = useMemo(() => {
    const has = new Set<ConfirmationFilter>();
    for (const e of scope) {
      const f = facts?.get(e.id);
      const a = !!f && f.events > 0;
      const b = !!f?.acceptedLive;
      if (a && !b) has.add("events");
      if (b && !a) has.add("accepted");
      if (!a && !b) has.add("none");
    }
    return FILTERS.filter((f) => has.has(f));
  }, [scope, facts]);

  const toggle = (f: ConfirmationFilter) =>
    setKeep((prev) => {
      const next = new Set(prev);
      if (next.has(f)) next.delete(f);
      else next.add(f);
      return next;
    });

  const rows = scope.filter((e) => rowShown(facts?.get(e.id), keep));

  return (
    <div className="run-confirmations" data-spec-id="WID-098" data-testid="run-confirmations">
      {offered.length > 0 && (
        <div role="group" aria-label="Run signs" className="run-image-tabs" data-spec-id="CON-040" data-testid="run-sign-filter">
          {offered.map((f) => (
            <label key={f} data-testid={`run-sign-${f}`}>
              <input type="checkbox" checked={keep.has(f)} onChange={() => toggle(f)} /> {FILTER_LABEL[f]}
            </label>
          ))}
        </div>
      )}
      {facts === null ? (
        <p data-testid="run-confirmations-loading">reading the operation log…</p>
      ) : rows.length === 0 ? (
        <p data-testid="run-confirmations-empty">no element in scope matches the kept signs</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>element</th>
              <th>confirmed</th>
              <th>events in window</th>
              <th>acceptance (live)</th>
              <th>last seen</th>
              <th>run</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((e) => {
              const f = facts.get(e.id);
              const a = !!f && f.events > 0;
              const b = !!f?.acceptedLive;
              return (
                <tr
                  key={e.id}
                  data-testid="run-confirmation-row"
                  data-element-id={e.id}
                  data-confirmed={a || b ? "true" : "false"}
                  onClick={() => onSelect(e.id)}
                >
                  <td>
                    {e.id} {e.title}
                  </td>
                  <td data-testid="run-confirmation-status">{a || b ? "confirmed" : "not confirmed"}</td>
                  <td data-testid="run-confirmation-events">
                    {a ? (
                      <span data-testid="run-confirmation-sign" data-sign="events" title="sign (a): events in window">
                        {f!.events}
                      </span>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td data-testid="run-confirmation-accepted">
                    {b && f!.runId ? (
                      // The sign (b) marker is itself the link to its evidence, the run.
                      <a
                        data-testid="run-confirmation-sign"
                        data-sign="accepted"
                        title="sign (b): acceptance passed on a live run — open the evidence"
                        href={runHref(f!.runId)}
                        onClick={(ev) => ev.stopPropagation()}
                      >
                        passed
                      </a>
                    ) : b ? (
                      <span data-testid="run-confirmation-sign" data-sign="accepted" title="sign (b): acceptance passed on a live run">
                        passed
                      </span>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td data-testid="run-confirmation-time">
                    {f?.lastTs ? <time dateTime={f.lastTs}>{new Date(f.lastTs).toLocaleString()}</time> : "—"}
                  </td>
                  <td>
                    {f?.runId ?? f?.lastRunId ? (
                      <a data-testid="run-confirmation-run-link" href={runHref((f.runId ?? f.lastRunId)!)} onClick={(ev) => ev.stopPropagation()}>
                        {f.runId ?? f.lastRunId}
                      </a>
                    ) : (
                      "—"
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}
