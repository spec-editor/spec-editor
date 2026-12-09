"use client";

/**
 * RemovedBreakpointPanel — what the Breakpoint Inspector (WID-020) renders
 * when the breakpoint it was asked for has been removed: a `?breakpoint=<id>`
 * link captured before the removal (bookmarked, pasted, replayed from
 * history), or the app loading straight onto one.
 *
 * Removal is a DETACH, so that link still resolves — the record is retained
 * with `lifecycle_state = removed` and every other field untouched (FIE-022).
 * This panel is therefore a record rather than a workspace: it shows the
 * retained captured context, screenshot, dialogue transcript and occurrence
 * history as they were, under the "This breakpoint was removed" heading, and
 * offers not one control — no restore, no undo, no "put it back", because the
 * board has none to offer. The copy and the heading come from
 * `shell/breakpointRemovedState.ts`, the same module that decides the link is
 * a removed one, so the two cannot drift apart.
 *
 * The inspector's own mutating sections (binding Confirm/Reject, the dialogue
 * composer, Formulate) stay where they are and take
 * `readOnlyControlProps()` from that module — disabled, and saying why — so
 * the read-only state is one decision applied everywhere rather than a per
 * control judgement call.
 *
 * @implements CON-011 — the deep-link clause: a link to a removed breakpoint
 * does not 404, it renders this read-only state over the retained record;
 * and the no-undo clause as it reaches the screen — nothing here restores a
 * removed breakpoint.
 */

import {
  BREAKPOINT_REMOVED_HEADING,
  BREAKPOINT_REMOVED_NOTE,
  type RemovedBreakpointRecord,
} from "@/shell/breakpointRemovedState";

export interface RemovedBreakpointPanelProps {
  /** The retained record, exactly as storage still holds it. */
  record: RemovedBreakpointRecord;
}

export function RemovedBreakpointPanel({ record }: RemovedBreakpointPanelProps) {
  return (
    <div
      className="bp-inspector panel panel-padded"
      data-spec-id="CON-011"
      data-testid={`bp-removed-${record.id}`}
      aria-label={`${record.title} — ${BREAKPOINT_REMOVED_HEADING}`}
    >
      <div className="bp-removed-banner" role="status" data-testid="bp-removed-banner">
        <p className="bp-amber-note">{BREAKPOINT_REMOVED_HEADING}</p>
        <p className="bp-empty-note">{BREAKPOINT_REMOVED_NOTE}</p>
      </div>

      <div className="detail-section">
        <div className="detail-section-title">Captured context</div>
        {record.capturedContext.length === 0 ? (
          <p className="bp-empty-note">No context was captured.</p>
        ) : (
          <table className="report-table" data-testid="bp-removed-context">
            <tbody>
              {record.capturedContext.map((row) => (
                <tr key={row.label}>
                  <td className="bp-kv-key">{row.label}</td>
                  <td className="bp-kv-value">{row.value}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {record.screenshotUrl ? (
          // Plain `img`, not a lightbox trigger: opening one would be a
          // control, and this panel has none.
          <img
            className="bp-screenshot"
            src={record.screenshotUrl}
            alt={`Screenshot captured for ${record.title}`}
            data-testid="bp-removed-screenshot"
          />
        ) : null}
      </div>

      <div className="detail-section">
        <div className="detail-section-title">Dialogue transcript</div>
        {record.transcript.length === 0 ? (
          <p className="bp-empty-note">The dialogue was never started.</p>
        ) : (
          <div className="bp-transcript" data-testid="bp-removed-transcript">
            {record.transcript.map((turn) => (
              <div key={turn.id} className="bp-bubble">
                <div className="bp-bubble-meta">
                  <span className="bp-bubble-by">{turn.author}</span>
                </div>
                <div className="bp-bubble-text">{turn.text}</div>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="detail-section">
        <div className="detail-section-title">Occurrence history</div>
        {record.occurrences.length === 0 ? (
          <p className="bp-empty-note">No occurrences were recorded.</p>
        ) : (
          <ul className="bp-captures-list" data-testid="bp-removed-occurrences">
            {record.occurrences.map((occurrence) => (
              <li key={occurrence.id} className="bp-capture-item">
                <span className="bp-capture-ts">{occurrence.at}</span>
                {occurrence.note ? <div className="bp-capture-note">{occurrence.note}</div> : null}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
