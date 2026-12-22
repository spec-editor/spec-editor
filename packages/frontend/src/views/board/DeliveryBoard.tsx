"use client";

/**
 * views/board/DeliveryBoard.tsx — the board of the design × dynamic tab
 * «Delivery»: the seven delivery lanes for one window, loaded in a single
 * `delivery_board` MCP call. No duty summary, costs or semantic index here.
 *
 * When the payload's `stand` shows the last successful deploy older than the
 * last task closure, a board-level warning (lag in hours, and since when
 * deploy fails) shows above the lanes and goes away once a deploy is newer.
 *
 * @implements WID-084
 * @implements WID-143 — lanes ordered as dispatch; cards show only id, title and lane state; priority facts are in the right panel (CON-202).
 * @implements REQ-045
 * @implements CON-050 — run the engine now from the board toolbar; row actions in card menus.
 * @implements CON-051 — breakpoint lifecycle actions in breakpoint row card menus.
 * @implements CON-219 — Delivery Board respects prefers-reduced-motion: reduce and emits zero runtime errors.
 * @implements CON-220 — card freshness tier classification, < 15m breathing dot, and live SSE lane-move detection.
 * @implements CON-224 — Board card 2px logarithmic SLA time-in-lane bar and Recently changed spotlight toggle.
 * @implements CON-224.render_board_time_in_lane_and_spotlight
 * @implements REQ-023 — deprecated/archived rows are left out by default; lane
 * counters come from the same filtered rows; "Show archive" brings them back marked.
 * @implements COM-3041 — milestone filter narrows cards and shows progress and main blocker.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { journalReloadChannel } from "@/mcp/journalReloadChannel";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { BreakpointRowActions, isBreakpointId } from "@/components/breakpoints/BreakpointRowActions";
import { uiText } from "@/config/uiPresentation";
import { isArchivedOrDeprecated, visibleTreeElements } from "@/edit/archiveVisibility";
import { standStaleness } from "@/views/timeline/standStaleness";
import {
  CardColumns,
  cardFreshnessTier,
  formatWhen,
  SPOTLIGHT_OPTIONS,
  whenTitle,
  type SpotlightWindow,
} from "./DeliveryColumns";
import { extractRowPreviousStage } from "./featureRows";
import { orderByRank, OWNER_RANK_CHANGED } from "./ownerRank";
import type { Usage } from "./usage";
import { actionKey, confirmText, sendAction, type DeliveryAction } from "./deliveryActions";

interface BoardRow {
  element: string;
  source: string | null;
  plan: string | null;
  where_now: { state: string; [k: string]: unknown };
  last_plan_event: string | null;
  title?: string | null;
  progress?: { done: number; total: number } | null;
  age?: string | null;
  next_step: string | null;
  question_id: string | null;
  status?: string;
  archived?: boolean;
  /** COM-2331: owner rank (higher served first), queue position and attempt. */
  owner_rank?: number | null;
  queue_position?: number | null;
  attempt?: number | null;
  /** COM-2331 tie-breakers after the owner rank: wave, source severity (age is `age`). */
  wave?: number | null;
  severity?: string | null;
  usage?: Usage;
  /** REQ-356: why the card cannot move; absent when nothing blocks it. */
  waiting?: WaitingBadge | null;
  /** WID-084: current stage and time spent in that stage from the flow projection (E6). */
  flow_budget?: FlowBudget | null;
  /** CON-224: optional direct stage duration and previous stage metadata. */
  time_in_stage_s?: number | null;
  prev_stage?: string | null;
  previous_stage?: string | null;
}

export interface FlowBudget {
  stage: string;
  time_in_stage_s: number;
  budget_s?: number | null;
  overrun_s?: number;
  is_over_budget?: boolean;
  prev_stage?: string | null;
  previous_stage?: string | null;
}

interface WaitingBadge {
  reason: string;
  blocker: string;
  waited_minutes?: number | null;
}

interface BoardLane {
  lane: string;
  count: number;
  rows: BoardRow[];
}

export interface ParallelismKpi {
  day?: string;
  slots: number;
  coder_runs?: number;
  mean_coders_at_once: number;
  idle_slot_share_while_approved_work: number;
  holds_by_cause: {
    element_queue: number;
    file_hold: number;
    canary: number;
    disk: number;
    promotion: number;
  };
  holds_total?: number;
  line?: string;
}

export interface MilestoneOption {
  id: string;
  title?: string | null;
  kind?: string | null;
  target?: string | null;
}

export interface MilestoneMainBlocker {
  element: string;
  title?: string | null;
  reason: string;
}

export interface MilestoneSummary {
  id: string;
  title?: string | null;
  ready: number;
  total: number;
  progress: string;
  summary?: string;
  main_blocker?: MilestoneMainBlocker | null;
}

interface BoardPayload {
  available: boolean;
  reason?: string;
  window: string;
  lanes: BoardLane[];
  /** COM-3041: available milestones for filtering and selected milestone summary. */
  milestones?: MilestoneOption[];
  milestone?: MilestoneSummary | null;
  /** ISO timestamps; each absent when unknown. */
  deploy_failing?: { signature: string | null; since: string; plans_waiting: number; last_failed_at?: string | null } | null;
  deploy_failed_hosts?: { host: string; consecutive_failed_deploys: number }[];
  project_mismatch_per_hour?: number;
  parallelism_kpi?: ParallelismKpi | null;
  stand?: { last_deploy_at?: string | null; last_closure_at?: string | null; deploy_broken_since?: string | null };
}

function ms(ts?: string | null): number | undefined {
  const t = ts ? Date.parse(ts) : NaN;
  return Number.isNaN(t) ? undefined : t;
}

/** Lane ids in board order — the seven lanes render even when empty. */
const LANES = ["analysis", "manager", "coding", "testing", "devops", "owner", "closed_unconfirmed"];

/** Lower-cased, trimmed key with every run of non-alphanumerics as one underscore. */
export function normalizeReasonKey(reason: string): string {
  return reason.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
}

/**
 * Human text of a reason: the catalog entry of its normalized key, with the
 * state's round count interpolated; the text as received when none matches.
 *
 * @implements CON-023
 */
export function reasonLabel(reason: string, rounds?: unknown): string {
  const key = `boardReason_${normalizeReasonKey(reason)}`;
  const text = uiText(key, rounds == null ? undefined : { rounds: String(rounds) });
  return text === key ? reason.trim() : text;
}

/**
 * Human label of "where now": the state caption plus the same detail. The
 * detail drops the row's own ids (element, source, plan) — e.g. the task id
 * `analyze-source:SRC-1` — since the other columns already show them.
 *
 * @implements WID-084 — each id appears once per row.
 */
export function whereNowLabel(w: BoardRow["where_now"], ids: Array<string | null | undefined> = []): string {
  const label = uiText(`boardWhereNow_${w.state}`);
  if (w.reason) return `${label}: ${reasonLabel(String(w.reason), w.rounds ?? w.round_count)}`;
  let detail = w.task_id ?? w.question_id ?? w.gate ?? w.deploy_state ?? w.phase ?? w.minutes;
  if (typeof detail === "string") {
    let text: string = detail;
    for (const id of ids) {
      if (!id) continue;
      const esc = id.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      text = text.replace(new RegExp(`(?<![A-Za-z0-9-])${esc}(?![A-Za-z0-9])`, "g"), "");
    }
    detail = text.replace(/:{2,}/g, ":").replace(/^[\s:]+|[\s:]+$/g, "");
  }
  return detail ? `${label}: ${String(detail)}` : label;
}

/**
 * Text of the waiting badge: reason, blocker and, for a parked verification,
 * how long it has waited. A blocker that is the card itself is not repeated.
 *
 * @implements REQ-356
 */
export function waitingLabel(w: WaitingBadge, cardId: string): string {
  const key = `boardWaiting_${normalizeReasonKey(w.reason)}`;
  const text = uiText(key);
  const reason = text === key ? reasonLabel(w.reason) : text;
  const what = w.blocker === cardId ? reason : `${reason} ${w.blocker}`;
  const waited = w.waited_minutes == null ? "" : `, ${uiText("boardWaitingFor", { minutes: String(w.waited_minutes) })}`;
  return `${uiText("boardWaiting", { what })}${waited}`;
}

/**
 * Source cell of a row: empty when the row is the source itself, so a source
 * row does not repeat its id as element.
 *
 * @implements WID-084
 */
export function sourceCell(row: Pick<BoardRow, "element" | "source">): string | null {
  return row.source && row.source !== row.element ? row.source : null;
}

/** Human label of "next step"; the machine value goes to the tooltip. */
/** @implements CON-073 — the deploy-incident banner text: «resolved N min ago» once no plan waits and the last failure is over an hour old. */
export function deployFailingText(
  d: { signature: string | null; since: string; plans_waiting: number; last_failed_at?: string | null },
  now: number = Date.now(),
): string {
  const last = Date.parse(d.last_failed_at ?? d.since);
  if (d.plans_waiting === 0 && !Number.isNaN(last) && now - last > 3_600_000) {
    return `resolved ${Math.floor((now - last) / 60_000)} min ago`;
  }
  return `deploy failing: ${d.signature ?? "unknown"} since ${formatWhen(d.since)}, ${d.plans_waiting} plans waiting`;
}

// @implements COM-2922
export function parallelismKpiText(kpi: ParallelismKpi): string {
  const mean = kpi.mean_coders_at_once.toFixed(2);
  const idlePct = Math.round(kpi.idle_slot_share_while_approved_work * 100);
  const h = kpi.holds_by_cause;
  return (
    `Coder pool: ${mean}/${kpi.slots} mean coders, ` +
    `${idlePct}% idle slots w/ approved work — holds: ` +
    `element queue ${h.element_queue}, file hold ${h.file_hold}, ` +
    `canary ${h.canary}, disk ${h.disk}, promotion ${h.promotion}`
  );
}

// @implements COM-3041
export function milestoneSummaryText(ms: MilestoneSummary): string {
  const label = ms.title && ms.title !== ms.id ? `${ms.id} (${ms.title})` : ms.id;
  const progress = ms.progress || ms.summary || `${ms.ready} of ${ms.total} ready`;
  const blocker = ms.main_blocker
    ? `Main blocker: ${ms.main_blocker.element} — ${ms.main_blocker.reason}`
    : "Main blocker: none";
  return `${label}: ${progress} · ${blocker}`;
}

export function nextStepLabel(step: string): string {
  return uiText(`boardNextStep_${step}`);
}

/**
 * Human label of a flow stage from the presentation catalog; falls back to
 * sentence-cased words when an unknown stage key arrives.
 *
 * @implements WID-084
 * @implements WID-084.render_delivery_board
 */
export function stageLabel(stage: string): string {
  const key = `boardStage_${normalizeReasonKey(stage)}`;
  const text = uiText(key);
  if (text !== key) return text;
  const words = stage.trim().replace(/_/g, " ");
  return words ? words[0].toUpperCase() + words.slice(1) : "";
}

/**
 * Formats an element's time spent in its current stage (seconds) for the
 * delivery board.
 *
 * @implements WID-084
 * @implements WID-084.render_delivery_board
 */
export function formatStageTime(seconds: number): string {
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

/** @implements REQ-023 — rows and count of a lane from one filtered set. */
export function visibleLane(lane: BoardLane, showArchive = false): BoardLane {
  // @implements CON-098 — the Analysis lane lists only sources, never HOST- or other elements.
  const own = lane.lane === "analysis" ? lane.rows.filter((r) => r.source === r.element && !r.element.startsWith("HOST-")) : lane.rows;
  // WID-143: the lane lists cards as the engine dispatches them — owner rank first.
  const rows = orderByRank(visibleTreeElements(own, { showArchive }).map((r) => ({ ...r, ownerRank: typeof r.owner_rank === "number" ? r.owner_rank : null })));
  return { ...lane, rows, count: rows.length };
}

/** @implements CON-220 — maps each card element id on a board payload to its lane id. */
function boardCardLanes(payload: BoardPayload): Map<string, string> {
  const lanes = new Map<string, string>();
  for (const raw of payload.lanes) {
    const own = visibleLane(raw, true);
    for (const row of own.rows) {
      lanes.set(row.element, raw.lane);
    }
  }
  return lanes;
}

// @implements CON-219
// @implements CON-219.render_delivery_reduced_motion
// @implements CON-220
// @implements CON-220.render_card_freshness
// @implements CON-224
// @implements CON-224.render_board_time_in_lane_and_spotlight
export function DeliveryBoard({
  window,
  elementId,
  showArchive: initialShowArchive = false,
  milestoneId: controlledMilestoneId,
  onMilestoneChange,
  onOpenElement,
  selectedId,
}: {
  window: string;
  /** Narrows the board to this element and its model-tree descendants. */
  elementId?: string | null;
  showArchive?: boolean;
  milestoneId?: string;
  onMilestoneChange?: (id: string) => void;
  onOpenElement?: (id: string) => void;
  selectedId?: string | null;
}) {
  const mcp = useMcp();
  // REQ-023: the board's "Show archive" toggle — off by default.
  const [showArchive, setShowArchive] = useState(initialShowArchive);
  // COM-3041: selected milestone id for narrowing the board.
  const [internalMilestoneId, setInternalMilestoneId] = useState<string>("");
  const milestoneId = controlledMilestoneId ?? internalMilestoneId;
  const changeMilestone = useCallback(
    (next: string) => {
      setInternalMilestoneId(next);
      onMilestoneChange?.(next);
    },
    [onMilestoneChange],
  );
  const [board, setBoard] = useState<BoardPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  // CON-050: the action awaiting confirmation, and results per row / board.
  const [pending, setPending] = useState<DeliveryAction | null>(null);
  const [results, setResults] = useState<Record<string, string>>({});
  // COM-2112: which session holds which task.
  const [holders, setHolders] = useState<{ task: string; session: string; model_family: string }[]>([]);
  // CON-220: track previous lane per card across live SSE refreshes to flag lane moves (E11).
  const prevLanesRef = useRef<Map<string, string> | null>(null);
  const [movedCardIds, setMovedCardIds] = useState<Set<string>>(() => new Set());
  // CON-224: Recently changed spotlight toolbar window (Off | 15m | 1h | 24h, E14) and SSE previous-lane fallback.
  const [spotlight, setSpotlight] = useState<SpotlightWindow>("off");
  const [prevLaneByCard, setPrevLaneByCard] = useState<Record<string, string>>({});

  useEffect(() => {
    mcp
      .callToolJson<{ holders?: { task: string; session: string; model_family: string }[] }>("show_task_holder", {})
      .then((r) => setHolders(r.holders ?? []))
      .catch(() => setHolders([]));
  }, [mcp]);

  const fetchBoard = useCallback(
    (isSseRefresh: boolean): Promise<void> => {
      if (!isSseRefresh) {
        setBoard(null);
      }
      setError(null);
      const args: Record<string, string> = { window };
      if (elementId) args.element_id = elementId;
      if (milestoneId) args.milestone_id = milestoneId;
      return mcp
        .callToolJson<BoardPayload>("delivery_board", args)
        .then((next) => {
          const nextLanes = boardCardLanes(next);
          const prevLanes = prevLanesRef.current;
          if (isSseRefresh && prevLanes !== null) {
            const moved = new Set<string>();
            const movedFrom: Record<string, string> = {};
            for (const [el, lane] of nextLanes) {
              const prev = prevLanes.get(el);
              if (prev !== undefined && prev !== lane) {
                moved.add(el);
                movedFrom[el] = uiText(`boardLane_${prev}`);
              }
            }
            setMovedCardIds(moved);
            if (Object.keys(movedFrom).length > 0) {
              setPrevLaneByCard((cur) => ({ ...cur, ...movedFrom }));
            }
          } else {
            setMovedCardIds(new Set());
          }
          prevLanesRef.current = nextLanes;
          setBoard(next);
        })
        .catch((e: unknown) => {
          if (!isSseRefresh || prevLanesRef.current === null) {
            setError(e instanceof Error ? e.message : "delivery_board failed");
          }
        });
    },
    [mcp, window, elementId, milestoneId],
  );

  const load = useCallback(() => {
    prevLanesRef.current = null;
    void fetchBoard(false);
  }, [fetchBoard]);

  const refreshFromSse = useCallback(() => fetchBoard(true), [fetchBoard]);

  useEffect(() => {
    load();
    globalThis.addEventListener(OWNER_RANK_CHANGED, load);
    return () => globalThis.removeEventListener(OWNER_RANK_CHANGED, load);
  }, [load]);

  useEffect(
    () =>
      journalReloadChannel.subscribe(
        ["elements", "delivery", "questions", "breakpoints", "gates"],
        refreshFromSse,
      ),
    [refreshFromSse],
  );

  const confirmAction = useCallback(() => {
    if (!pending) return;
    const a = pending;
    setPending(null);
    void sendAction(mcp, a).then((r) => {
      setResults((m) => ({ ...m, [actionKey(a)]: r.text }));
      if (r.ok) load();
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mcp, pending]);

  if (error) return <ErrorBanner message={error} hint="delivery_board" onRetry={load} />;
  if (!board) return <LoadingState source="delivery_board" onRetry={load} />;

  const staleness = standStaleness({
    lastDeployAt: ms(board.stand?.last_deploy_at),
    lastClosureAt: ms(board.stand?.last_closure_at),
    brokenSince: ms(board.stand?.deploy_broken_since),
  });

  return (
    <div className="delivery-board" data-spec-id="WID-084" data-testid="delivery-board">
      {holders.length > 0 && (
        <ul className="delivery-task-holders" data-spec-id="CON-196" data-testid="delivery-task-holders">
          {holders.map((h) => (
            <li key={h.task}>
              {h.task}: {h.session}
              {h.model_family ? ` (${h.model_family})` : ""}
            </li>
          ))}
        </ul>
      )}
      {staleness && (
        <div className="timeline-stale-stand" role="alert" data-testid="delivery-stand-stale">
          {uiText("timelineStandStale", { hours: staleness.lagHours })}
          {staleness.brokenSince !== undefined
            ? `; ${uiText("timelineDeployBroken", { since: formatWhen(new Date(staleness.brokenSince).toISOString()) })}`
            : ""}
        </div>
      )}
      {(board.project_mismatch_per_hour ?? 0) > 0 && (
        <div className="timeline-stale-stand" role="alert" data-testid="delivery-project-mismatch">
          project_mismatch_per_hour: {board.project_mismatch_per_hour}
        </div>
      )}
      {board.deploy_failing && (
        <div className="timeline-stale-stand" role="alert" data-spec-id="CON-073" data-testid="delivery-deploy-failing" title={whenTitle(board.deploy_failing.since)}>
          {deployFailingText(board.deploy_failing)}
        </div>
      )}
      {(board.deploy_failed_hosts ?? []).map((h) => (
        <div key={h.host} className="timeline-stale-stand" role="alert" data-spec-id="CON-073" data-testid="delivery-deploy-failed-host">
          {h.host}: deploy_failed, {h.consecutive_failed_deploys} consecutive failed deploys
        </div>
      ))}
      {board.parallelism_kpi && (
        <div className="delivery-parallelism-kpi" data-testid="delivery-parallelism-kpi">
          {parallelismKpiText(board.parallelism_kpi)}
        </div>
      )}
      <button type="button" className="toolbar-btn" onClick={() => setPending({ kind: "engine" })} data-testid="delivery-action-engine">
        Run engine now
      </button>
      {results.board && <span data-testid="delivery-result-board">{results.board}</span>}
      {pending && (
        <div role="alertdialog" aria-label={confirmText(pending)} data-testid="delivery-confirm">
          <span>{confirmText(pending)}</span>
          <button type="button" className="toolbar-btn" onClick={confirmAction} data-testid="delivery-confirm-ok">Confirm</button>
          <button type="button" className="toolbar-btn" onClick={() => setPending(null)} data-testid="delivery-confirm-cancel">Cancel</button>
        </div>
      )}
      <button
        type="button"
        className={`toolbar-btn tree-archive-toggle ${showArchive ? "active" : ""}`}
        onClick={() => setShowArchive((v) => !v)}
       
        data-testid="delivery-archive-toggle"
        aria-pressed={showArchive}
      >
        {uiText("treeShowArchive")}
      </button>
      <select
        className="toolbar-btn delivery-milestone-filter"
        aria-label="Milestone"
        data-testid="delivery-milestone-filter"
        value={milestoneId}
        onChange={(e) => changeMilestone(e.target.value)}
      >
        <option value="">All milestones</option>
        {(board.milestones ?? []).map((m) => (
          <option key={m.id} value={m.id}>
            {m.title && m.title !== m.id ? `${m.id} — ${m.title}` : m.id}
          </option>
        ))}
        {milestoneId && !(board.milestones ?? []).some((m) => m.id === milestoneId) && (
          <option value={milestoneId}>
            {board.milestone?.title && board.milestone.title !== milestoneId
              ? `${milestoneId} — ${board.milestone.title}`
              : milestoneId}
          </option>
        )}
      </select>
      <div
        role="group"
        aria-label="Recently changed"
        className="delivery-spotlight-toggle"
        data-spec-id="CON-224"
        data-testid="delivery-spotlight"
        data-spotlight={spotlight}
      >
        <span className="delivery-spotlight-label">Recently changed</span>
        {SPOTLIGHT_OPTIONS.map((opt) => (
          <button
            key={opt.value}
            type="button"
            className={`toolbar-btn${spotlight === opt.value ? " active" : ""}`}
            aria-pressed={spotlight === opt.value}
            data-testid={`delivery-spotlight-${opt.value}`}
            data-spotlight-option={opt.value}
            onClick={() => setSpotlight(opt.value)}
          >
            {opt.label}
          </button>
        ))}
      </div>
      {milestoneId && board.milestone && (
        <div
          className="delivery-milestone-summary"
          data-testid="delivery-milestone-summary"
        >
          <span data-testid="delivery-milestone-progress">
            {board.milestone.title && board.milestone.title !== board.milestone.id
              ? `${board.milestone.id} (${board.milestone.title})`
              : board.milestone.id}
            : {board.milestone.progress || board.milestone.summary || `${board.milestone.ready} of ${board.milestone.total} ready`}
          </span>
          {" · "}
          <span data-testid="delivery-milestone-blocker">
            {board.milestone.main_blocker
              ? `Main blocker: ${board.milestone.main_blocker.element} — ${board.milestone.main_blocker.reason}`
              : "Main blocker: none"}
          </span>
        </div>
      )}
      {board.reason && (
        <p className="empty-state">{uiText("boardUnavailable", { reason: board.reason })}</p>
      )}
      <CardColumns
        selectedId={selectedId}
        onOpen={onOpenElement}
        spotlight={spotlight}
        columns={LANES.map((id) => board.lanes.find((l) => l.lane === id) ?? { lane: id, count: 0, rows: [] }).map((raw) => {
          const lane = visibleLane(raw, showArchive);
          // The suffix appears only when a collapsed (hidden) group exists.
          const hidden = showArchive ? 0 : raw.rows.length - lane.rows.length;
          return {
            id: lane.lane,
            title: uiText(`boardLane_${lane.lane}`),
            count: lane.count,
            suffix: hidden > 0 ? <span data-testid="delivery-lane-deprecated">{uiText("boardDeprecatedSuffix", { n: hidden })}</span> : undefined,
            cards: lane.rows.map((row) => {
              const whereNow = whereNowLabel({ state: row.where_now.state });
              const rowResult = results[row.element] ?? (row.source ? results[row.source] : undefined);
              const rawTimeInStage =
                row.flow_budget && typeof row.flow_budget.time_in_stage_s === "number"
                  ? row.flow_budget.time_in_stage_s
                  : typeof row.time_in_stage_s === "number"
                    ? row.time_in_stage_s
                    : null;
              const timeInStageSec =
                rawTimeInStage !== null && Number.isFinite(rawTimeInStage) ? Math.max(0, rawTimeInStage) : null;
              return {
                id: row.element,
                archived: isArchivedOrDeprecated(row),
                // @implements WID-084 — each id appears once per row; omit source when it repeats element.
                source: sourceCell(row),
                title: row.title,
                // @implements WID-143 — lane state only; priority and dependency facts belong in CON-202.
                whereNowTitle: row.where_now.state,
                whereNow,
                // @implements WID-084.render_delivery_board — current stage and time in stage from flow projection (E6).
                stage: row.flow_budget?.stage ? stageLabel(row.flow_budget.stage) : null,
                timeInStage: row.flow_budget && timeInStageSec !== null ? formatStageTime(timeInStageSec) : null,
                isOverBudget: Boolean(row.flow_budget?.is_over_budget),
                // @implements CON-220 @implements CON-220.render_card_freshness — freshness tier and live SSE lane-move flag.
                timeInStageSec,
                freshnessTier: timeInStageSec !== null ? cardFreshnessTier(timeInStageSec) : null,
                laneMoved: movedCardIds.has(row.element),
                // @implements CON-224 @implements CON-224.render_board_time_in_lane_and_spotlight — lane SLA & mover pill metadata.
                lane: lane.lane,
                previousStage: extractRowPreviousStage(row) ?? prevLaneByCard[row.element] ?? null,
                // @implements WID-084 — last plan event in card footer; next step and question id in hover popup.
                lastEvent: row.last_plan_event ? formatWhen(row.last_plan_event) : null,
                lastEventTitle: row.last_plan_event ? whenTitle(row.last_plan_event) : undefined,
                nextStep: row.next_step ? nextStepLabel(row.next_step) : null,
                nextStepTitle: row.next_step ?? undefined,
                questionId: row.question_id ?? null,
                waiting: row.waiting ? waitingLabel(row.waiting, row.element) : null,
                // @implements WID-084 @implements CON-050 @implements CON-051 — row actions in card kebab menu.
                actions: (
                  <>
                    {row.source && (
                      <button
                        type="button"
                        className="toolbar-btn"
                        onClick={() => setPending({ kind: "reanalyze", sourceId: row.source! })}
                        data-testid="delivery-action-reanalyze"
                      >
                        Re-analyze
                      </button>
                    )}
                    {isBreakpointId(row.element) && (
                      <BreakpointRowActions breakpointId={row.element} title={row.title ?? undefined} />
                    )}
                    <button
                      type="button"
                      className="toolbar-btn"
                      onClick={() => setPending({ kind: "replan", elementId: row.element })}
                      data-testid="delivery-action-replan"
                    >
                      Re-plan
                    </button>
                    {rowResult && (
                      <span data-testid="delivery-result-row">
                        {rowResult} — {whereNow}
                      </span>
                    )}
                  </>
                ),
              };
            }),
          };
        })}
      />
    </div>
  );
}
