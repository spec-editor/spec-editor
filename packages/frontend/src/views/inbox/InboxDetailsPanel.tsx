"use client";

/**
 * @implements WID-047
 * @implements REQ-055
 * @implements REQ-062
 *
 * Side panel for the currently selected Inbox row: view/status, a link to
 * the source (run/agent/delivery element) via the app's routing, the full
 * question/blocking/failure text, the history of prior attempts/answers,
 * and the actions moved from the selected row. Nothing is reserved when
 * no row is open; the shell docks this content in its standard right panel.
 *
 * Closing (Esc or the close button) only clears the panel — the caller owns
 * row selection and must not clear it on close, so the list's highlighted
 * row survives.
 */
import { useEffect, useRef, useState } from "react";
import { uiText } from "@/config/uiPresentation";
import type { InboxItemDetails } from "./inboxDetails";
import { InboxRowActions } from "./InboxRowActions";
import { QuestionText } from "./QuestionText";

export interface InboxDetailsPanelProps {
  item: InboxItemDetails | null;
  onClose: () => void;
  /** Opens an id mentioned in the text (COM-580); null keeps it plain text. */
  resolveId?: (id: string) => (() => void) | null;
}

export function InboxDetailsPanel({ item, onClose, resolveId }: InboxDetailsPanelProps) {
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const [showRaw, setShowRaw] = useState(false);

  useEffect(() => setShowRaw(false), [item?.id]);

  useEffect(() => {
    if (item) closeButtonRef.current?.focus();
  }, [item?.id]);

  useEffect(() => {
    if (!item) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [item, onClose]);

  if (!item) {
    return (
      <div className="inbox-details-hint" data-spec-id="WID-047">
        {uiText("inboxSelectItem")}
      </div>
    );
  }

  return (
    <div
      className="inbox-details-panel"
      data-spec-id="WID-047"
      role="complementary"
      aria-label="Inbox item details"
    >
      <div className="inbox-details-panel-header">
        <span className="inbox-details-panel-kind">{item.kind}</span>
        <span className="inbox-details-panel-id">{item.id}</span>
        <span className="inbox-details-panel-status">{item.status}</span>
        <button
          ref={closeButtonRef}
          type="button"
          className="inbox-details-panel-close"
          onClick={onClose}
          aria-label="Close details panel"
        >
          ×
        </button>
      </div>

      {item.source && (
        <a
          className="inbox-details-panel-source"
          href={item.source.href ?? "#"}
          onClick={(e) => {
            if (item.source?.onOpen) {
              e.preventDefault();
              item.source.onOpen();
            }
          }}
        >
          {item.source.label}
        </a>
      )}

      {item.actions && item.actions.length > 0 && (
        <InboxRowActions
          actions={item.actions}
          containerClassName="inbox-details-panel-actions"
          actionClassName="inbox-details-panel-action"
        />
      )}
      {item.actionForm && <div className="owner-inbox-screen-row-form">{item.actionForm}</div>}
      {item.actionError && <div className="owner-inbox-screen-row-error" role="alert">⚠️ {item.actionError}</div>}

      {(item.element || item.planId || item.rule || item.boundary || (item.failedCriteria && item.failedCriteria.length > 0)) && (
        <dl className="inbox-details-panel-delivery">
          {item.element && (
            <>
              <dt>Element</dt>
              <dd>
                <a
                  className="inbox-details-panel-element"
                  href={item.element.href ?? "#"}
                  onClick={(e) => {
                    if (item.element?.onOpen) {
                      e.preventDefault();
                      item.element.onOpen();
                    }
                  }}
                >
                  {item.element.label}
                </a>
              </dd>
            </>
          )}
          {item.planId && (
            <>
              <dt>Plan</dt>
              <dd className="inbox-details-panel-plan">{item.planId}</dd>
            </>
          )}
          {item.rule && (
            <>
              <dt>Rule</dt>
              <dd className="inbox-details-panel-rule">{item.rule}</dd>
            </>
          )}
          {item.boundary && (
            <>
              <dt>Autonomy boundary</dt>
              <dd className="inbox-details-panel-boundary">{item.boundary}</dd>
            </>
          )}
          {item.failedCriteria && item.failedCriteria.length > 0 && (
            <>
              <dt>Failed criteria</dt>
              <dd className="inbox-details-panel-criteria">{item.failedCriteria.join(", ")}</dd>
            </>
          )}
        </dl>
      )}

      {item.refusal ? (
        <div className="inbox-details-panel-refusal">
          <div className="inbox-details-panel-text">{item.refusal.title}</div>
          <ul className="inbox-details-panel-findings">
            {item.refusal.findings.map((f, i) => (
              <li key={i} className="inbox-details-panel-finding">
                <strong>{f.kind}</strong> “{f.quote}” — {f.note}
              </li>
            ))}
          </ul>
          {item.refusal.analysisRef && (
            <details className="inbox-details-panel-analysis">
              <summary>Analysis</summary>
              <QuestionText text={item.refusal.analysisRef} resolve={resolveId} />
            </details>
          )}
          <ul className="inbox-details-panel-options">
            {item.refusal.options.map((o) => (
              <li key={o.id} className="inbox-details-panel-option">
                {o.id} — {o.description}
              </li>
            ))}
          </ul>
          {item.refusal.raw !== undefined && (
            <>
              <button type="button" className="inbox-details-panel-action" onClick={() => setShowRaw((v) => !v)}>
                {showRaw ? "Hide raw" : "Show raw"}
              </button>
              {showRaw && <pre className="inbox-details-panel-raw">{JSON.stringify(item.refusal.raw, null, 2)}</pre>}
            </>
          )}
        </div>
      ) : (
        <QuestionText className="inbox-details-panel-text" text={item.text} resolve={resolveId} />
      )}

      {!item.refusal && !item.actions?.length && item.options && item.options.length > 0 && (
        <ul className="inbox-details-panel-options">
          {item.options.map((option) => (
            <li key={option} className="inbox-details-panel-option">
              {option}
            </li>
          ))}
        </ul>
      )}

      {item.decision && (
        <dl className="inbox-details-panel-decision">
          <dt>Verdict</dt>
          <dd className="inbox-details-panel-decision-verdict">{item.decision.verdict}</dd>
          <dt>By</dt>
          <dd className="inbox-details-panel-decision-by">{item.decision.by}</dd>
          {item.decision.reason && (
            <>
              <dt>Reason</dt>
              <dd className="inbox-details-panel-decision-reason">{item.decision.reason}</dd>
            </>
          )}
          {item.decision.rationale && (
            <>
              <dt>Rationale</dt>
              <dd className="inbox-details-panel-decision-rationale">{item.decision.rationale}</dd>
            </>
          )}
          {item.decision.evidenceRefs && item.decision.evidenceRefs.length > 0 && (
            <>
              <dt>Evidence</dt>
              <dd>
                <ul className="inbox-details-panel-decision-evidence">
                  {item.decision.evidenceRefs.map((ref) => (
                    <li key={ref}>{ref}</li>
                  ))}
                </ul>
              </dd>
            </>
          )}
        </dl>
      )}

      {item.history && item.history.length > 0 && (
        <ul className="inbox-details-panel-history">
          {item.history.map((entry) => (
            <li key={entry.id} className="inbox-details-panel-history-entry">
              {entry.when && <span className="inbox-details-panel-history-when">{entry.when}</span>}
              {entry.actor && <span className="inbox-details-panel-history-actor">{entry.actor}</span>}
              <span className="inbox-details-panel-history-summary">{entry.summary}</span>
            </li>
          ))}
        </ul>
      )}


    </div>
  );
}
