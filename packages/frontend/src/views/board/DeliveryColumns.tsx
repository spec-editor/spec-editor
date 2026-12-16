"use client";

/**
 * views/board/DeliveryColumns.tsx — the seven delivery lanes as side-by-side
 * columns of cards. One card per element in flight; the board scrolls
 * horizontally when the columns do not fit.
 *
 * @implements WID-084
 * @implements CON-050
 * @implements CON-051
 * @implements CON-088
 * @implements CON-128
 * @implements CON-112
 * @implements WID-143 — a card stays plain: id, title, lane state.
 * @implements REQ-356 — a blocked card also shows its waiting badge.
 */
import { useState, type ReactNode } from "react";
import { ElementTicker } from "@/components/ElementTicker";

export interface CardData {
  id: string;
  archived?: boolean;
  /** @implements WID-084 — source element id when distinct from `id`. */
  source?: string | null;
  title?: string | null;
  whereNow: ReactNode;
  whereNowTitle?: string;
  /** @implements WID-084.render_delivery_board — current stage and time in stage from the flow projection (E6). */
  stage?: string | null;
  timeInStage?: string | null;
  isOverBudget?: boolean;
  /** @implements WID-084 — last plan event, next step and question id. */
  lastEvent?: string | null;
  lastEventTitle?: string;
  nextStep?: string | null;
  nextStepTitle?: string;
  questionId?: string | null;
  /** Text of the waiting badge; absent when nothing blocks the card. */
  waiting?: string | null;
  /** @implements WID-084 @implements CON-050 @implements CON-051 — row action controls in the card kebab menu. */
  actions?: ReactNode;
}

export interface ColumnData {
  id: string;
  title: string;
  count: number;
  suffix?: ReactNode;
  cards: CardData[];
}

const ISO_RE = /\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?/g;

function isTimestamp(value: string): boolean {
  return /^\d{4}-\d{2}-\d{2}T/.test(value) && !Number.isNaN(Date.parse(value));
}

/** Relative age ("2 h ago") of an ISO timestamp; non-timestamps pass through. */
export function relativeAge(value: string, now: number = Date.now()): string {
  if (!isTimestamp(value)) return value;
  const min = Math.max(0, Math.floor((now - Date.parse(value)) / 60000));
  if (min < 1) return "just now";
  if (min < 60) return `${min} min ago`;
  if (min < 1440) return `${Math.floor(min / 60)} h ago`;
  return `${Math.floor(min / 1440)} d ago`;
}

/**
 * The UI's single timestamp formatter: every ISO timestamp in the text as local
 * 24-hour "day.month HH:mm" (31.10 23:32); other text passes through.
 *
 * @implements CON-127
 * @implements CON-154
 */
export function formatWhen(iso: string): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return iso.replace(ISO_RE, (m) => {
    if (!isTimestamp(m)) return m;
    const d = new Date(m);
    return `${p(d.getDate())}.${p(d.getMonth() + 1)} ${p(d.getHours())}:${p(d.getMinutes())}`;
  });
}

/**
 * The UI's single period formatter (start → end): a period within one local day
 * shows the date once (07.11 17:27 → 21:56), across days both dates; a missing
 * end is "—".
 *
 * @implements CON-154
 */
export function formatPeriod(start: string, end?: string | null): string {
  const from = formatWhen(start);
  if (!end) return `${from} → —`;
  const to = formatWhen(end);
  const sameDay = isTimestamp(start) && isTimestamp(end) && new Date(start).toDateString() === new Date(end).toDateString();
  return `${from} → ${sameDay ? to.slice(to.indexOf(" ") + 1) : to}`;
}

/** Tooltip of a formatted time: the raw ISO value and the relative age. */
export function whenTitle(iso: string, now: number = Date.now()): string {
  return iso.replace(ISO_RE, (m) => (isTimestamp(m) ? `${m} (${relativeAge(m, now)})` : m));
}

export function CardColumns({
  columns,
  selectedId,
  onOpen,
}: {
  columns: ColumnData[];
  selectedId?: string | null;
  onOpen?: (id: string) => void;
}) {
  // The where-now text is shown in a popup while the pointer is over the card
  // (fixed position, so it never resizes the card).
  // @implements REQ-403 — no height cap: the title and lane state wrap in full.
  const [hover, setHover] = useState<{ id: string; left: number; top: number } | null>(null);
  // Ticker clicks must not also trigger the card's own open.
  const open = (id: string) => onOpen?.(id);
  return (
    <div className="card-columns" data-spec-id="CON-088" data-testid="delivery-columns">
      {columns.map((col) => (
        <section key={col.id} className="card-column" data-testid={`delivery-lane-${col.id}`}>
          <h3 className="aspect-header card-column-header" data-spec-id="CON-022">
            {col.title}
            <span className="element-archived-badge" data-testid="delivery-lane-count">{col.count}</span>
            {col.suffix}
          </h3>
          {col.cards.map((c) => (
            <article
              key={c.id}
              className={`card${selectedId === c.id ? " card-selected" : ""}`}
              data-spec-id="WID-143"
              data-testid="delivery-row"
              data-archived={c.archived ? "true" : undefined}
              aria-current={selectedId === c.id ? "true" : undefined}
              tabIndex={0}
              onMouseEnter={(e) => {
                if (e.currentTarget.querySelector("details.card-menu[open]")) return;
                const r = e.currentTarget.getBoundingClientRect();
                setHover({ id: c.id, left: r.left, top: r.bottom });
              }}
              onMouseLeave={() => setHover(null)}
              onClick={(e) => {
                if ((e.target as HTMLElement).closest("[data-testid='element-link'], [data-testid='delivery-question-link'], details.card-menu, .edit-confirm-overlay")) return;
                onOpen?.(c.id);
              }}
              onKeyDown={(e) => { if (e.key === "Enter" && e.target === e.currentTarget) onOpen?.(c.id); }}
            >
              <header className="card-head">
                <strong><ElementTicker id={c.id} onSelect={open} /></strong>
                {c.source && <ElementTicker id={c.source} onSelect={open} />}
                {c.title && <span className="card-title">{c.title}</span>}
              </header>
              <div className="card-where" data-testid="delivery-lane-state">{c.whereNow}</div>
              {(c.stage || c.timeInStage) && (
                // @implements WID-084.render_delivery_board
                <div
                  className="card-flow-stage"
                  data-testid="delivery-flow-stage"
                  data-over-budget={c.isOverBudget ? "true" : undefined}
                >
                  {c.stage && <span data-testid="delivery-stage">{c.stage}</span>}
                  {c.timeInStage && <span className="card-stage-time" data-testid="delivery-time-in-stage">{c.timeInStage}</span>}
                </div>
              )}
              {c.waiting && (
                <span className="element-archived-badge" data-testid="delivery-waiting-badge">{c.waiting}</span>
              )}
              {/* @implements REQ-517 — keep the question link directly touch-reachable on the card without hover. */}
              {c.questionId && (
                <a
                  className="link-btn"
                  href={`?view=inbox&element=${encodeURIComponent(c.questionId)}`}
                  data-testid="delivery-question-link"
                  onClick={(e) => e.stopPropagation()}
                >
                  {c.questionId}
                </a>
              )}
              {(c.lastEvent || c.actions) && (
                <footer className="card-foot">
                  {c.lastEvent ? (
                    <span className="card-event" title={c.lastEventTitle} data-testid="delivery-last-event">{c.lastEvent}</span>
                  ) : (
                    <span />
                  )}
                  {c.actions && (
                    // @implements WID-084 @implements CON-050 @implements CON-051
                    <details
                      className="card-menu"
                      onClick={(e) => e.stopPropagation()}
                      onToggle={(e) => { if (e.currentTarget.open) setHover(null); }}
                    >
                      <summary aria-label="Card actions">⋮</summary>
                      <div className="card-menu-items">{c.actions}</div>
                    </details>
                  )}
                </footer>
              )}
              {hover?.id === c.id && (
                <div
                  className="card-where card-where-popup"
                  role="tooltip"
                  style={{ position: "fixed", left: hover.left, top: hover.top, zIndex: 20, maxWidth: 320, padding: "4px 8px", background: "var(--bg-panel)", border: "1px solid var(--border)", borderRadius: 4 }}
                >
                  <div title={c.whereNowTitle} data-testid="delivery-where-now">{c.whereNow}</div>
                  {c.nextStep && (
                    <div title={c.nextStepTitle} data-testid="delivery-next-step">{c.nextStep}</div>
                  )}
                </div>
              )}
            </article>
          ))}
        </section>
      ))}
    </div>
  );
}
