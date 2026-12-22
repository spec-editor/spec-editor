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
 * @implements CON-219 — card freshness, time-in-lane and spotlight elements respect prefers-reduced-motion: reduce.
 * @implements CON-220 — card freshness tier classification, < 15m breathing dot, and SSE lane-move marker.
 * @implements CON-224 — 2px logarithmic lane-SLA time-in-lane bottom bar, spotlight dimming, and compact mover pill.
 * @implements CON-224.render_board_time_in_lane_and_spotlight
 * @implements WID-143 — a card stays plain: id, title, lane state.
 * @implements REQ-356 — a blocked card also shows its waiting badge.
 */
import { useState, type ReactNode } from "react";
import { ElementTicker } from "@/components/ElementTicker";
import {
  classifyFreshnessTier,
  computeLogSlaFillPct,
  formatCompactAge,
  isSpotlightDimmed,
  LANE_SLA_SECONDS,
  SPOTLIGHT_OPTIONS,
  spotlightWindowSeconds,
  type SpotlightWindow,
} from "./featureRows";

export {
  classifyFreshnessTier,
  computeLogSlaFillPct,
  formatCompactAge,
  isSpotlightDimmed,
  LANE_SLA_SECONDS,
  SPOTLIGHT_OPTIONS,
  spotlightWindowSeconds,
  type SpotlightWindow,
};

export type CardFreshnessTier = "fresh" | "neutral" | "warm" | "stale";

/** @implements CON-224 @implements CON-224.render_board_time_in_lane_and_spotlight */
export const FRESHNESS_BAR_COLOR: Record<CardFreshnessTier, string> = {
  fresh: "var(--freshness-fresh)",
  neutral: "var(--freshness-neutral)",
  warm: "var(--freshness-warm)",
  stale: "var(--freshness-stale)",
};

/**
 * Classifies an element's time spent in its current stage (seconds) into one of
 * four freshness tiers:
 * - `< 15m` (`< 900s`): `"fresh"` (E7)
 * - `15m – 2h` (`900s` – `< 7200s`): `"neutral"` (E8)
 * - `2h – 12h` (`7200s` – `43200s`): `"warm"` (E9)
 * - `> 12h` (`> 43200s`): `"stale"` (E10)
 *
 * @implements CON-220
 * @implements CON-220.render_card_freshness
 */
export function cardFreshnessTier(timeInStageSec: number): CardFreshnessTier {
  const sec = Math.max(0, timeInStageSec);
  if (sec < 15 * 60) return "fresh";
  if (sec < 2 * 3600) return "neutral";
  if (sec <= 12 * 3600) return "warm";
  return "stale";
}

function formatFreshnessAge(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${total} s`;
  if (total < 3600) {
    const min = Math.floor(total / 60);
    const remS = total % 60;
    return remS > 0 ? `${min} min ${remS} s` : `${min} min`;
  }
  const h = Math.floor(total / 3600);
  const remMin = Math.floor((total % 3600) / 60);
  return remMin > 0 ? `${h} h ${remMin} min` : `${h} h`;
}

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
  /** @implements CON-220 — seconds in current stage, freshness tier, and live SSE lane-move flag. */
  timeInStageSec?: number | null;
  freshnessTier?: CardFreshnessTier | null;
  laneMoved?: boolean;
  /** @implements CON-224 — lane key override for expected SLA lookup and optional previous stage for spotlight mover pill. */
  lane?: string | null;
  previousStage?: string | null;
  spotlightWindow?: SpotlightWindow;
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

// @implements CON-219
// @implements CON-219.render_delivery_reduced_motion
// @implements CON-220
// @implements CON-220.render_card_freshness
// @implements CON-224
// @implements CON-224.render_board_time_in_lane_and_spotlight
export function CardColumns({
  columns,
  selectedId,
  onOpen,
  spotlight = "off",
}: {
  columns: ColumnData[];
  selectedId?: string | null;
  onOpen?: (id: string) => void;
  spotlight?: SpotlightWindow;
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
          {col.cards.map((c) => {
            const hasTimedStage = typeof c.timeInStageSec === "number" && Number.isFinite(c.timeInStageSec);
            const tier: CardFreshnessTier | null =
              c.freshnessTier ??
              (hasTimedStage ? cardFreshnessTier(c.timeInStageSec!) : null);
            const freshnessAge =
              c.timeInStage ??
              (hasTimedStage ? formatFreshnessAge(c.timeInStageSec!) : null);
            const showFreshnessDot = tier === "fresh" && Boolean(freshnessAge);
            // @implements CON-224.render_board_time_in_lane_and_spotlight — spotlight dimming & mover pill (E15).
            const activeSpotlight: SpotlightWindow = c.spotlightWindow ?? spotlight;
            const dimmed = activeSpotlight !== "off" && isSpotlightDimmed(c.timeInStageSec, activeSpotlight);
            const prevStage =
              typeof c.previousStage === "string" && c.previousStage.trim() ? c.previousStage.trim() : null;
            const compactAge = formatCompactAge(c.timeInStageSec) ?? c.timeInStage ?? null;
            const showMoverPill = activeSpotlight !== "off" && !dimmed && Boolean(prevStage && compactAge);
            // @implements CON-224.render_board_time_in_lane_and_spotlight — 2px logarithmic lane-SLA bottom bar (E13).
            const rawLane = (c.lane ?? col.id ?? "").trim().toLowerCase();
            const stageFallback = (c.stage ?? "").trim().toLowerCase();
            const slaLane =
              rawLane in LANE_SLA_SECONDS
                ? rawLane
                : stageFallback in LANE_SLA_SECONDS
                  ? stageFallback
                  : rawLane || "analysis";
            const slaSeconds = LANE_SLA_SECONDS[slaLane] ?? 2 * 3600;
            const showTimeInLaneBar = hasTimedStage && tier !== null;
            const slaFillPct = showTimeInLaneBar ? computeLogSlaFillPct(c.timeInStageSec, slaLane) : 0;
            const cardClassName = [
              "card",
              selectedId === c.id ? "card-selected" : "",
              tier ? `card--freshness-${tier}` : "",
              c.laneMoved ? "card--lane-moved" : "",
              dimmed ? "card--spotlight-dimmed" : "",
            ]
              .filter(Boolean)
              .join(" ");
            return (
              <article
                key={c.id}
                className={cardClassName}
                data-spec-id="WID-143"
                data-testid="delivery-row"
                data-archived={c.archived ? "true" : undefined}
                data-freshness={tier ?? undefined}
                data-lane-moved={c.laneMoved ? "true" : undefined}
                data-spotlight={activeSpotlight === "off" ? undefined : dimmed ? "dimmed" : "recent"}
                style={dimmed ? { opacity: 0.35 } : undefined}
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
                {(c.stage || c.timeInStage || showFreshnessDot) && (
                  // @implements WID-084.render_delivery_board @implements CON-220.render_card_freshness
                  <div
                    className="card-flow-stage"
                    data-testid="delivery-flow-stage"
                    data-over-budget={c.isOverBudget ? "true" : undefined}
                  >
                    {c.stage && <span data-testid="delivery-stage">{c.stage}</span>}
                    {showFreshnessDot ? (
                      <span
                        className="card-freshness-dot"
                        data-spec-id="CON-220"
                        data-testid="delivery-freshness-dot"
                      >
                        {"• "}
                        <span className="card-stage-time" data-testid="delivery-time-in-stage">
                          {freshnessAge}
                        </span>
                      </span>
                    ) : (
                      c.timeInStage && (
                        <span className="card-stage-time" data-testid="delivery-time-in-stage">
                          {c.timeInStage}
                        </span>
                      )
                    )}
                  </div>
                )}
                {showMoverPill && (
                  <span
                    className="card-mover-pill"
                    data-spec-id="CON-224"
                    data-testid="delivery-mover-pill"
                  >
                    {`from ${prevStage} · ${compactAge}`}
                  </span>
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
                {showTimeInLaneBar && tier && (
                  <div
                    className="card-time-in-lane card-time-in-lane-bar"
                    data-spec-id="CON-224"
                    data-testid="delivery-time-in-lane-bar"
                    data-lane={slaLane}
                    data-sla-seconds={slaSeconds}
                    data-freshness={tier}
                    role="progressbar"
                    aria-label={`Time in ${slaLane} lane`}
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-valuenow={Math.round(slaFillPct * 100) / 100}
                    style={{ height: 2 }}
                  >
                    <div
                      className={`card-time-in-lane-fill card-time-in-lane-fill--${tier}`}
                      data-testid="delivery-time-in-lane-fill"
                      data-freshness={tier}
                      style={{
                        width: `${slaFillPct}%`,
                        height: "100%",
                        backgroundColor: FRESHNESS_BAR_COLOR[tier],
                      }}
                    />
                  </div>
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
            );
          })}
        </section>
      ))}
    </div>
  );
}
