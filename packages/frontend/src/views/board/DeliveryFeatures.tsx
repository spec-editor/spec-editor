"use client";

/**
 * The «Features» tab of the Delivery view: one row per open source with
 * stage, progress, where now, waits for and a row menu; rows expand to their
 * elements; filters, a Done today fold and a folded Backlog with Start.
 *
 * @implements CON-170
 * @implements CON-172
 * @implements CON-173
 * @implements CON-173.filter_delivery_sources
 * @implements CON-174
 * @implements CON-204 — the priority notice names only the moved item, its new position and followers.
 * @implements CON-219 — Features freshness, progress/stage-time bars and spotlight respect prefers-reduced-motion: reduce.
 * @implements CON-222 — Features row segmented stage-time mini-bar with active-stage fallback and pulsing tip.
 * @implements CON-222.render_stage_time_minibar
 * @implements CON-225 — Features freshness indicator, Recently changed spotlight toggle and 80×6px segmented stage-time mini-bar.
 * @implements CON-225.render_features_freshness_and_minibar
 * @implements WID-143 — drag or row menu (To top, Raise, Lower, Pause), Undo notice, Priority log.
 */
import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { formatStageTime, nextStepLabel, type MilestoneOption, type MilestoneSummary } from "./DeliveryBoard";
import { moveRanks, writeOwnerAttrs, type RankAction, type RankChange } from "./ownerRank";
import { fmtCost, fmtTime, type Usage } from "./usage";
import {
  buildFeatureRows,
  computeLogSlaFillPct,
  groupFeaturesByRelease,
  isSpotlightDimmed,
  MINI_BAR_STAGES,
  splitFeatures,
  SPOTLIGHT_OPTIONS,
  DEFAULT_FILTERS,
  STAGES,
  type FeatureFilters,
  type FeatureRow,
  type FeatureSourceRow,
  type FreshnessTier,
  type MiniBarStage,
  type SpotlightWindow,
} from "./featureRows";

const FRESHNESS_BORDER_COLOR: Record<FreshnessTier, string> = {
  fresh: "var(--success)",
  neutral: "var(--border)",
  warm: "var(--warning)",
  stale: "var(--error)",
};

const MINI_BAR_STAGE_COLOR: Record<MiniBarStage, string> = {
  analysis: "var(--accent)",
  coding: "var(--lifecycle-progress, var(--accent))",
  testing: "var(--warning)",
  devops: "var(--success)",
};

// @implements CON-222
// @implements CON-222.render_stage_time_minibar
// @implements CON-225
// @implements CON-225.render_features_freshness_and_minibar
function FeatureStageMiniBar({ row }: { row: FeatureRow }) {
  const totalS = MINI_BAR_STAGES.reduce((acc, s) => acc + row.stageDurations[s], 0);
  const activeStage = row.activeMiniBarStage;
  const activeHasSegment = Boolean(row.hasStageDurations && activeStage && row.stageDurations[activeStage] > 0);
  const fallbackFillPct = activeStage
    ? row.timeInStageS != null && row.timeInStageS > 0
      ? Math.max(12, computeLogSlaFillPct(row.timeInStageS, activeStage))
      : row.timeInStageS === 0
        ? 12
        : 25
    : row.done
      ? 100
      : 0;

  const summaryParts = row.hasStageDurations
    ? MINI_BAR_STAGES
        .filter((s) => row.stageDurations[s] > 0)
        .map((s) => `${s}: ${formatStageTime(row.stageDurations[s])}`)
    : activeStage && row.timeInStageS != null
      ? [`${activeStage}: ${formatStageTime(row.timeInStageS)}`]
      : [row.stage];
  const label = `Stage time — ${summaryParts.join(", ")}`;

  return (
    <span
      className="features-stage-minibar"
      data-spec-id="CON-222"
      data-testid="features-stage-minibar"
      data-fallback={row.hasStageDurations ? undefined : "true"}
      data-active-stage={activeStage ?? undefined}
      role="img"
      aria-label={label}
      title={label}
      style={{
        display: "inline-flex",
        alignItems: "center",
        width: 80,
        height: 6,
        borderRadius: 999,
        overflow: "hidden",
        background: "var(--bg-input)",
        border: "1px solid var(--border)",
        verticalAlign: "middle",
        flexShrink: 0,
        position: "relative",
      }}
    >
      {row.hasStageDurations && totalS > 0 ? (
        <>
          {MINI_BAR_STAGES.map((stage) => {
            const dur = row.stageDurations[stage];
            if (dur <= 0) return null;
            const pct = (dur / totalS) * 100;
            const isActive = !row.done && activeStage === stage;
            return (
              <span
                key={stage}
                className={`features-stage-minibar-segment features-stage-minibar-segment--${stage}${isActive ? " features-stage-minibar-segment--active" : ""}`}
                data-testid={`features-stage-segment-${stage}`}
                data-stage={stage}
                data-active={isActive ? "true" : undefined}
                style={{
                  width: `${pct}%`,
                  height: "100%",
                  background: MINI_BAR_STAGE_COLOR[stage],
                  position: "relative",
                  display: "inline-block",
                }}
              >
                {isActive && (
                  <span
                    className="features-stage-minibar-tip"
                    data-testid="features-stage-minibar-tip"
                    data-stage={stage}
                    style={{
                      position: "absolute",
                      right: 0,
                      top: 0,
                      width: 3,
                      height: "100%",
                      borderRadius: 999,
                      background: "var(--text)",
                    }}
                  />
                )}
              </span>
            );
          })}
          {!row.done && activeStage && !activeHasSegment && (
            <span
              className="features-stage-minibar-tip"
              data-testid="features-stage-minibar-tip"
              data-stage={activeStage}
              style={{
                display: "inline-block",
                width: 3,
                height: "100%",
                borderRadius: 999,
                background: MINI_BAR_STAGE_COLOR[activeStage],
                flexShrink: 0,
              }}
            />
          )}
        </>
      ) : activeStage ? (
        <span
          className={`features-stage-minibar-segment features-stage-minibar-segment--${activeStage} features-stage-minibar-segment--active`}
          data-testid={`features-stage-segment-${activeStage}`}
          data-stage={activeStage}
          data-active="true"
          style={{
            width: `${fallbackFillPct}%`,
            height: "100%",
            background: MINI_BAR_STAGE_COLOR[activeStage],
            position: "relative",
            display: "inline-block",
          }}
        >
          <span
            className="features-stage-minibar-tip"
            data-testid="features-stage-minibar-tip"
            data-stage={activeStage}
            style={{
              position: "absolute",
              right: 0,
              top: 0,
              width: 3,
              height: "100%",
              borderRadius: 999,
              background: "var(--text)",
            }}
          />
        </span>
      ) : null}
    </span>
  );
}

type GroupByMode = "none" | "release";
const GROUP_BY_STORAGE_KEY = "specEditor.featuresGroupBy";

function loadGroupByMode(): GroupByMode {
  try {
    return typeof sessionStorage !== "undefined" && sessionStorage.getItem(GROUP_BY_STORAGE_KEY) === "release"
      ? "release"
      : "none";
  } catch {
    return "none";
  }
}

function FeatureProgressBar({
  confirmed,
  tested,
  total,
}: {
  confirmed: number;
  tested: number;
  total: number;
}) {
  const denom = total || 1;
  const confirmedPct = Math.min(100, (confirmed / denom) * 100);
  const testedPct = Math.min(100 - confirmedPct, (tested / denom) * 100);
  const label = tested > 0
    ? `${confirmed} of ${total} confirmed, ${tested} tested`
    : `${confirmed} of ${total} confirmed`;
  return (
    <div className="features-progress-cell">
      <span className="features-progress-text">
        {confirmed} of {total}
        {tested > 0 && <span data-testid="features-tested"> · {tested} tested</span>}
      </span>
      <span
        className="features-progress-bar"
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={denom}
        aria-valuenow={confirmed}
        title={label}
        data-testid="features-progress-bar"
      >
        {confirmedPct > 0 && (
          <span
            className="features-progress-confirmed"
            style={{ width: `${confirmedPct}%` }}
            data-testid="features-progress-confirmed"
          />
        )}
        {testedPct > 0 && (
          <span
            className="features-progress-tested"
            style={{ width: `${testedPct}%` }}
            data-testid="features-progress-tested"
          />
        )}
      </span>
    </div>
  );
}

interface Payload {
  lanes: Array<{ lane: string; rows: FeatureSourceRow[] }>;
  /** COM-2340: equivalent cost and time per source, summed by the server. */
  feature_usage?: Record<string, Usage>;
  /** COM-3041 / CON-173: available milestones and active milestone summary. */
  milestones?: MilestoneOption[];
  milestone?: MilestoneSummary | null;
}

// @implements CON-173
// @implements CON-173.filter_delivery_sources
// @implements CON-219
// @implements CON-219.render_delivery_reduced_motion
// @implements CON-222
// @implements CON-222.render_stage_time_minibar
// @implements CON-225
// @implements CON-225.render_features_freshness_and_minibar
export function DeliveryFeatures({
  window,
  sourceKind,
  onSourceKindChange,
  milestoneId: controlledMilestoneId,
  onMilestoneChange,
  onOpenPath,
  onReorder,
}: {
  window: string;
  sourceKind?: FeatureFilters["type"];
  onSourceKindChange?: (kind: FeatureFilters["type"]) => void;
  milestoneId?: string;
  onMilestoneChange?: (id: string) => void;
  onOpenPath?: (id: string) => void;
  onReorder?: (movedId: string) => void;
}) {
  const mcp = useMcp();
  const [payload, setPayload] = useState<Payload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filters, setFilters] = useState<FeatureFilters>(DEFAULT_FILTERS);
  const [internalMilestoneId, setInternalMilestoneId] = useState<string>("");
  const activeMilestoneId = controlledMilestoneId ?? internalMilestoneId;
  const [groupBy, setGroupBy] = useState<GroupByMode>(loadGroupByMode);
  const [collapsedGroups, setCollapsedGroups] = useState<Record<string, boolean>>({});
  const [spotlight, setSpotlight] = useState<SpotlightWindow>("off");
  const [open, setOpen] = useState<string | null>(null);
  const [starting, setStarting] = useState<string | null>(null);
  // WID-143: the last change awaiting Undo, the Priority log, and the dragged row.
  const [notice, setNotice] = useState<{ changes: RankChange[]; text: string } | null>(null);
  const [log, setLog] = useState<RankChange[]>([]);
  const [dragId, setDragId] = useState<string | null>(null);
  const [why, setWhy] = useState<string | null>(null);

  const changeMilestone = useCallback(
    (next: string) => {
      setInternalMilestoneId(next);
      onMilestoneChange?.(next);
    },
    [onMilestoneChange],
  );

  const load = useCallback(() => {
    setError(null);
    const args: Record<string, string> = { window };
    if (activeMilestoneId) args.milestone_id = activeMilestoneId;
    mcp.callToolJson<Payload>("delivery_board", args).then(setPayload).catch((e: unknown) => setError(e instanceof Error ? e.message : "delivery_board failed"));
  }, [mcp, window, activeMilestoneId]);
  useEffect(load, [load]);

  const effectiveType = sourceKind ?? filters.type;
  const effectiveFilters = useMemo<FeatureFilters>(
    () => ({ ...filters, type: effectiveType, milestone: activeMilestoneId || undefined }),
    [filters, effectiveType, activeMilestoneId],
  );
  const rows = useMemo(() => (payload ? buildFeatureRows(payload.lanes, new Date(), payload.feature_usage) : []), [payload]);
  const { table, doneToday, backlog } = useMemo(() => splitFeatures(rows, effectiveFilters), [rows, effectiveFilters]);
  const releaseGroups = useMemo(() => (groupBy === "release" ? groupFeaturesByRelease(table) : []), [groupBy, table]);
  const rankById = useMemo(() => new Map(table.map((r, i) => [r.id, i + 1])), [table]);
  const [showDoneToday, setShowDoneToday] = useState(false);

  const changeGroupBy = (next: GroupByMode) => {
    setGroupBy(next);
    try {
      sessionStorage.setItem(GROUP_BY_STORAGE_KEY, next);
    } catch {
      /* ignore unavailable storage */
    }
  };
  const toggleGroup = (label: string) => {
    setCollapsedGroups((prev) => ({ ...prev, [label]: !prev[label] }));
  };

  // Start approves the source; nothing is approved before it is activated.
  const start = useCallback(async (id: string) => {
    setStarting(id);
    try {
      const el = await mcp.callToolJson<{ aspect: string; element_type: string; title: string; derived_from?: string[]; attributes?: Record<string, unknown> }>("read_element", { element_id: id });
      await mcp.callToolJson("write_element", {
        id, intent: "update", aspect: el.aspect, element_type: el.element_type, title: el.title,
        derived_from: el.derived_from ?? [], attributes: { ...(el.attributes ?? {}), owner_approved: true },
      });
      load();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "start failed");
    } finally {
      setStarting(null);
    }
  }, [mcp, load]);

  // Every change is written to the source (journalled by the model) and logged with author, old and new rank.
  const commit = useCallback(async (changes: RankChange[], text: string, reverse = false, primaryId?: string) => {
    try {
      for (const c of changes) {
        const rank = reverse ? c.oldRank : c.newRank;
        await writeOwnerAttrs(
          mcp,
          c.id,
          { owner_rank: rank, owner_paused: reverse ? c.oldPaused : c.newPaused },
          { bestEffort: reverse || (primaryId !== undefined && c.id !== primaryId) },
        );
      }
      setLog((l) => [...(reverse ? changes.map((c) => ({ ...c, action: "undo" as RankAction, oldRank: c.newRank, newRank: c.oldRank, oldPaused: c.newPaused, newPaused: c.oldPaused })) : changes), ...l].slice(0, 20));
      setNotice(reverse ? null : { changes, text });
      if (!reverse && primaryId) onReorder?.(primaryId);
      load();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "rank change failed");
    }
  }, [mcp, load, onReorder]);

  const move = (id: string, action: "top" | "up" | "down" | "drag", index = 0) => {
    const moved = moveRanks(table, id, action, index);
    const paused = new Map(table.map((r) => [r.id, r.paused]));
    const target = action === "top" ? 0 : action === "up" ? table.findIndex((t) => t.id === id) - 1 : action === "down" ? table.findIndex((t) => t.id === id) + 1 : index;
    const position = Math.max(0, Math.min(target, table.length - 1)) + 1;
    const followers = table.length - position;
    void commit(moved.map((m) => ({ author: "owner", id: m.id, action, oldRank: m.oldRank, newRank: m.newRank, oldPaused: !!paused.get(m.id), newPaused: !!paused.get(m.id) })),
      `${id} moved to #${position} · its ${followers} ${followers === 1 ? "element follows" : "elements follow"}`, false, id);
  };
  const closeMenu = (e: { currentTarget: HTMLElement }) => e.currentTarget.closest("details")?.removeAttribute("open");
  const pause = (r: FeatureRow) =>
    void commit([{ author: "owner", id: r.id, action: r.paused ? "resume" : "pause", oldRank: r.ownerRank, newRank: r.ownerRank, oldPaused: r.paused, newPaused: !r.paused }], `${r.id} ${r.paused ? "resumed" : "paused"}`);

  const showUsage = [...table, ...doneToday].some((r) => r.usage && (r.usage.cost_usd != null || r.usage.time_s != null));

  if (error) return <ErrorBanner message={error} hint="delivery_board" onRetry={load} />;
  if (!payload) return <LoadingState source="delivery_board" onRetry={load} />;

  const renderRow = (r: FeatureRow, rank: number) => {
    const dimmed = isSpotlightDimmed(r.timeInStageS, spotlight);
    const showMoverPill = spotlight !== "off" && !dimmed && Boolean(r.previousStage && r.freshnessAge);
    return (
    <Fragment key={r.id}>
      <tr
        className={r.freshnessTier ? `features-row features-row--freshness-${r.freshnessTier}` : "features-row"}
        data-testid="features-row"
        data-feature={r.id}
        data-paused={r.paused ? "true" : undefined}
        data-freshness={r.freshnessTier ?? undefined}
        data-spotlight-state={spotlight === "off" ? undefined : dimmed ? "dimmed" : "mover"}
        style={dimmed ? { opacity: 0.35 } : undefined}
        draggable={!r.done}
        onDragStart={() => setDragId(r.id)}
        onDragOver={(e) => e.preventDefault()}
        onDrop={() => { if (dragId && dragId !== r.id) move(dragId, "drag", table.findIndex((t) => t.id === r.id)); setDragId(null); }}
        onClick={() => setOpen(open === r.id ? null : r.id)} aria-expanded={open === r.id}>
        <td
          data-testid="features-rank"
          data-freshness-accent={r.freshnessTier ?? undefined}
          style={r.freshnessTier ? { borderLeft: `3px solid ${FRESHNESS_BORDER_COLOR[r.freshnessTier]}` } : undefined}
          title={r.ownerRank == null ? "no owner rank: wave, severity, age" : `owner rank ${r.ownerRank}`}
        >
          {rank}
        </td>
        <td>
          <button type="button" className="toolbar-btn" data-testid="features-title" style={{ display: "block", textAlign: "left", maxWidth: "100%", whiteSpace: "normal" }} onClick={(e) => { e.stopPropagation(); onOpenPath?.(r.id); }}>
            <code data-testid="features-id" style={{ display: "block", fontFamily: "monospace" }}>{r.id}</code>
            <span>{r.title !== r.id ? r.title : "—"}</span>
          </button>
          {r.freshnessTier === "fresh" && r.freshnessAge && (
            <span
              className="features-freshness-dot"
              data-testid="features-freshness-dot"
              style={{ display: "inline-block", marginRight: 6, fontSize: 11, color: "var(--success)", whiteSpace: "nowrap" }}
            >
              • {r.freshnessAge}
            </span>
          )}
          {showMoverPill && (
            <span
              className="features-mover-pill"
              data-testid="features-mover-pill"
              style={{
                display: "inline-block",
                marginRight: 6,
                padding: "1px 6px",
                borderRadius: 999,
                border: "1px solid var(--border)",
                background: "var(--bg-panel)",
                fontSize: 11,
                whiteSpace: "nowrap",
              }}
            >
              from {r.previousStage} · {r.freshnessAge}
            </span>
          )}
          {r.paused && <span data-testid="features-paused"> paused</span>}
        </td>
        <td>
          <div style={{ display: "inline-flex", flexDirection: "column", gap: 4, alignItems: "flex-start" }}>
            <span data-testid="features-stage" style={{ borderRadius: 999, padding: "1px 8px", border: "1px solid currentColor", fontSize: 12 }}>{r.stage}</span>
            <FeatureStageMiniBar row={r} />
          </div>
        </td>
        <td data-testid="features-progress">
          <FeatureProgressBar confirmed={r.confirmed} tested={r.tested} total={r.total} />
        </td>
        <td data-testid="features-where-now">{r.whereNow || "—"}</td>
        <td data-testid="features-waits-for">{r.waitsFor || "—"}</td>
        {showUsage && <td data-testid="features-cost">{fmtCost(r.usage?.cost_usd)}</td>}
        {showUsage && <td data-testid="features-lead-time">{fmtTime(r.usage?.time_s)}</td>}
        <td>
          <details className="card-menu" data-testid="features-menu" onClick={(e) => e.stopPropagation()}>
            <summary aria-label={`Actions ${r.id}`}>⋯</summary>
            <div className="card-menu-items">
              <button type="button" className="toolbar-btn" data-testid="features-menu-top" onClick={(e) => { closeMenu(e); move(r.id, "top"); }}>To top</button>
              <button type="button" className="toolbar-btn" data-testid="features-menu-raise" onClick={(e) => { closeMenu(e); move(r.id, "up"); }}>Raise one step</button>
              <button type="button" className="toolbar-btn" data-testid="features-menu-lower" onClick={(e) => { closeMenu(e); move(r.id, "down"); }}>Lower one step</button>
              <button type="button" className="toolbar-btn" data-testid="features-menu-pause" onClick={(e) => { closeMenu(e); pause(r); }}>{r.paused ? "Resume" : "Pause"}</button>
              <button type="button" className="toolbar-btn" data-testid="features-menu-why" onClick={(e) => { closeMenu(e); setWhy(r.id); }}>Why is it here</button>
            </div>
          </details>
        </td>
      </tr>
      {open === r.id && r.elements.map((e) => (
        <tr key={e.id} data-testid="features-element">
          <td />
          <td>{e.id}</td>
          <td>{e.lane}</td>
          <td>{e.plan ?? "—"}</td>
          <td colSpan={showUsage ? 5 : 3}>{e.nextStep ? nextStepLabel(e.nextStep) : "—"}</td>
        </tr>
      ))}
    </Fragment>
    );
  };

  return (
    <div data-spec-id="CON-170" data-testid="delivery-features">
      <div data-spec-id="CON-173" style={{ display: "flex", gap: 8, marginBottom: 8, flexWrap: "wrap" }}>
        <select aria-label="Show" data-testid="features-show" value={filters.show} onChange={(e) => setFilters({ ...filters, show: e.target.value as FeatureFilters["show"] })}>
          <option value="open">Open</option><option value="done">Done</option><option value="all">All</option>
        </select>
        <select
          aria-label="Type"
          data-testid="features-type"
          value={effectiveType}
          onChange={(e) => {
            const nextType = e.target.value as FeatureFilters["type"];
            setFilters({ ...filters, type: nextType });
            onSourceKindChange?.(nextType);
          }}
        >
          <option value="feature">Features</option>
          <option value="bug">Bugs</option>
          <option value="technical">Technical</option>
          <option value="check">Checks</option>
          <option value="all">All</option>
        </select>
        <select aria-label="Stage" data-testid="features-stage-filter" value={filters.stage} onChange={(e) => setFilters({ ...filters, stage: e.target.value as FeatureFilters["stage"] })}>
          <option value="all">All stages</option>
          {STAGES.map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        <select
          aria-label="Milestone"
          data-testid="delivery-milestone-filter"
          value={activeMilestoneId}
          onChange={(e) => changeMilestone(e.target.value)}
        >
          <option value="">All milestones</option>
          {(payload.milestones ?? []).map((m) => (
            <option key={m.id} value={m.id}>
              {m.title && m.title !== m.id ? `${m.id} — ${m.title}` : m.id}
            </option>
          ))}
          {activeMilestoneId && !(payload.milestones ?? []).some((m) => m.id === activeMilestoneId) && (
            <option value={activeMilestoneId}>
              {payload.milestone?.title && payload.milestone.title !== activeMilestoneId
                ? `${activeMilestoneId} — ${payload.milestone.title}`
                : activeMilestoneId}
            </option>
          )}
        </select>
        <select aria-label="Group by" data-testid="features-group-by" value={groupBy} onChange={(e) => changeGroupBy(e.target.value as GroupByMode)}>
          <option value="none">No grouping</option>
          <option value="release">Group by Release</option>
        </select>
        <input type="search" aria-label="Search" placeholder="ID or title" data-testid="features-search" value={filters.search} onChange={(e) => setFilters({ ...filters, search: e.target.value })} />
        <div
          role="group"
          aria-label="Recently changed"
          data-spec-id="CON-225"
          data-testid="features-spotlight-toggle"
          data-spotlight={spotlight}
          style={{ display: "inline-flex", alignItems: "center", gap: 4 }}
        >
          <span style={{ fontSize: 12, color: "var(--text-muted)" }}>Recently changed</span>
          {SPOTLIGHT_OPTIONS.map((opt) => (
            <button
              key={opt.value}
              type="button"
              className={`toolbar-btn${spotlight === opt.value ? " active" : ""}`}
              aria-pressed={spotlight === opt.value}
              data-testid={`features-spotlight-${opt.value}`}
              data-spotlight-option={opt.value}
              onClick={() => setSpotlight(opt.value)}
            >
              {opt.label}
            </button>
          ))}
        </div>
      </div>
      {activeMilestoneId && payload.milestone && (
        <div
          className="delivery-milestone-summary"
          data-testid="delivery-milestone-summary"
        >
          <span data-testid="delivery-milestone-progress">
            {payload.milestone.title && payload.milestone.title !== payload.milestone.id
              ? `${payload.milestone.id} (${payload.milestone.title})`
              : payload.milestone.id}
            : {payload.milestone.progress || payload.milestone.summary || `${payload.milestone.ready} of ${payload.milestone.total} ready`}
          </span>
          {" · "}
          <span data-testid="delivery-milestone-blocker">
            {payload.milestone.main_blocker
              ? `Main blocker: ${payload.milestone.main_blocker.element} — ${payload.milestone.main_blocker.reason}`
              : "Main blocker: none"}
          </span>
        </div>
      )}
      {notice && (
        <div role="status" data-spec-id="CON-204" data-testid="features-priority-notice" style={{ whiteSpace: "nowrap", overflowX: "auto" }}>
          {notice.text} ·{" "}
          <button type="button" className="toolbar-btn" data-testid="features-undo" onClick={() => void commit(notice.changes, notice.text, true)}>Undo</button>
        </div>
      )}
      {why && (() => {
        const w = table.find((t) => t.id === why);
        return w && (
          <div role="status" data-testid="features-why">
            {w.id}: {w.ownerRank == null ? "no owner rank, ordered by wave, severity and age" : `owner rank ${w.ownerRank} is the first key, then wave, severity and age`}
            {w.paused ? "; paused by the owner" : ""}{" "}
            <button type="button" className="toolbar-btn" onClick={() => setWhy(null)}>Close</button>
          </div>
        );
      })()}
      <table data-testid="features-table" style={{ width: "100%", tableLayout: "auto", maxWidth: "100%" }}>
        <thead>
          <tr><th>#</th><th>Feature</th><th>Stage</th><th>Progress</th><th>Where now</th><th>Waits for</th>{showUsage && <th>Cost</th>}{showUsage && <th>Lead time</th>}<th /></tr>
        </thead>
        <tbody>
          {groupBy === "release"
            ? releaseGroups.map((group) => {
                const collapsed = Boolean(collapsedGroups[group.label]);
                return (
                  <Fragment key={group.label}>
                    <tr
                      className="features-release-group-row"
                      data-testid="features-release-group"
                      data-release={group.label}
                      aria-expanded={!collapsed}
                      onClick={() => toggleGroup(group.label)}
                    >
                      <td colSpan={showUsage ? 9 : 7}>
                        <div className="features-release-group-header">
                          <span className="features-release-group-title">
                            <span aria-hidden="true">{collapsed ? "▸" : "▾"}</span>{" "}
                            <strong>{group.label}</strong>{" "}
                            <span className="features-release-group-count">
                              ({group.rows.length} {group.rows.length === 1 ? "feature" : "features"})
                            </span>
                          </span>
                          <FeatureProgressBar confirmed={group.confirmed} tested={group.tested} total={group.total} />
                        </div>
                      </td>
                    </tr>
                    {!collapsed && group.rows.map((r) => renderRow(r, rankById.get(r.id) ?? 0))}
                  </Fragment>
                );
              })
            : table.map((r, i) => renderRow(r, i + 1))}
          {doneToday.length > 0 && (
            <>
              <tr data-testid="features-done-today" onClick={() => setShowDoneToday((v) => !v)}>
                <td colSpan={showUsage ? 9 : 7}>Done today ({doneToday.length})</td>
              </tr>
              {showDoneToday && doneToday.map((r, i) => renderRow(r, i + 1))}
            </>
          )}
        </tbody>
      </table>
      <details data-spec-id="WID-143" data-testid="features-priority-log">
        <summary>Priority log ({log.length})</summary>
        <ul>
          {log.map((c, i) => (
            <li key={i} data-testid="features-priority-log-item">
              {c.author}: {c.id} {c.action}, rank {c.oldRank ?? "—"} → {c.newRank ?? "—"}{c.oldPaused !== c.newPaused ? (c.newPaused ? ", paused" : ", resumed") : ""}
            </li>
          ))}
        </ul>
      </details>
      <details data-spec-id="CON-174" data-testid="features-backlog">
        <summary>Backlog ({backlog.length})</summary>
        <ul>
          {backlog.map((r) => (
            <li key={r.id} data-testid="features-backlog-item">
              {r.id} {r.title !== r.id ? r.title : ""}{" "}
              <button type="button" className="toolbar-btn" disabled={starting === r.id} data-testid="features-start" onClick={() => void start(r.id)}>Start</button>
            </li>
          ))}
        </ul>
      </details>
    </div>
  );
}
