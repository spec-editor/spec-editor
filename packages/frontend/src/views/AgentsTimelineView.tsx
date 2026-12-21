"use client";

/**
 * Design × dynamic "Agents" tab (`?time=design&media=dynamic`): the core
 * Timeline. It only composes `TimelineScreen` (SCR-010), which in turn
 * composes the lanes, density and details widgets. The data comes
 * from the journal through core tools only (`agentsTimelineData.ts`), so
 * without the cycle plugin the lanes show the analysis team's sessions; with
 * it, the execution roles' runs, deploys and incidents join the same axis.
 * With nothing selected the axis spans the whole observation window.
 *
 * @implements SCR-010
 * @implements WID-125
 * @implements REQ-214 — full-width main column with no detail open, no account-name line, light data
 * @implements WID-038 — one lane per agent role/slot
 * @implements WID-041 — hover card, pinned panel with Deliver links, run details
 * @implements WID-138 — the loader reads the whole chosen window
 * @implements WID-139 — a notice names the start of the shown data when the window is cut
 * @implements WID-160 — each role lane header shows the role's KPIs from kpi_values
 * @implements WID-092 — pipeline header strip and an explicitly opened pool/stand panel (CON-082)
 * @implements WID-171 — navigation to the Queues & Incoming summary panel
 * @implements WID-171.render_queues_incoming_panel
 */
import { useCallback, useMemo, useState } from "react";
import type { ViewComponentProps } from "@/shell/types";
import { ErrorBanner, LoadingState } from "@/components/ui";
import { AgentsPipelineHeader, AgentsPipelineSide } from "@/views/timeline/AgentsPipelineHeader";
import { QUEUES_INCOMING_VIEW_ID } from "@/views/board/QueuesIncomingPanel";
import { groupAgentsByTeam, laneOrder, useAgentTeams } from "@/views/timeline/agentTeams";
import { RoleKpis } from "@/views/kpi/RoleKpis";
import { useKpiValues } from "@/views/kpi/KpiViews";
import { TimelineScreen } from "@/screens/timeline/TimelineScreen";
import { scopeOfElement, useAgentsTimelineData } from "@/views/timeline/agentsTimelineData";
import { TimelineRunDetails, type TimelineRunHeader } from "@/views/timeline/TimelineRunDetails";
import type { TimelineElementDetails } from "@/views/timeline/timelineDetails";

/** The Deliver inspector's address for one element (tab «Delivery»). */
export function deliverHref(id: string): string {
  return `?element=${encodeURIComponent(id)}&time=design&media=dynamic&view=delivery`;
}

export function AgentsTimelineView({ window: observationWindow, setWindow, selectedId, onSelect, setViewMode }: ViewComponentProps) {
  const [showPool, setShowPool] = useState(false);
  const state = useAgentsTimelineData(observationWindow);
  const { elements } = state;
  const { data, error, windowStart, windowEnd, truncatedFrom } = state;

  // With an element selected, only the runs that worked on it or its descendants.
  const scoped = useMemo(() => {
    if (!data || !selectedId) return data;
    const scope = scopeOfElement(selectedId, elements);
    const touches = (id: string) => (data.details.get(id)?.relatedIds ?? []).some((r) => scope.has(r));
    return {
      ...data,
      agentRuns: data.agentRuns.filter((r) => touches(r.id)),
    };
  }, [data, selectedId, elements]);

  const kpiValues = useKpiValues();
  const teamOf = useAgentTeams();
  const roleOrder = useMemo(
    () => laneOrder(groupAgentsByTeam([...new Set((scoped?.agentRuns ?? []).map((r) => r.session).filter((s): s is string => !!s))], teamOf)),
    [scoped, teamOf],
  );

  const openInDeliver = useCallback(
    (id: string) => {
      onSelect(id);
      setViewMode("delivery");
    },
    [onSelect, setViewMode],
  );

  const detailsOf = useCallback(
    (id: string): TimelineElementDetails | null => {
      const item = data?.details.get(id);
      if (!item) return null;
      const { relatedIds, runId: _runId, ...fields } = item;
      return {
        ...fields,
        links: relatedIds.map((related) => ({
          label: `Open ${related} in Deliver`,
          href: deliverHref(related),
          onOpen: () => openInDeliver(related),
        })),
      };
    },
    [data, openInDeliver],
  );

  const pinnedExtra = useCallback(
    (details: TimelineElementDetails) => {
      if (details.kind !== "run") return null;
      const run = data?.agentRuns.find((r) => r.id === details.id);
      const header: TimelineRunHeader = {
        role: details.who,
        team: details.who ? teamOf(details.who) : undefined,
        task: details.what,
        start: run?.start,
        end: run?.end,
        duration: details.duration,
        outcome:
          details.outcome && details.reason && !details.outcome.includes(details.reason)
            ? `${details.outcome} (${details.reason})`
            : details.outcome,
        model: details.model,
        cost: details.cost,
        subagentCost: data?.details.get(details.id)?.subagentCost,
        elementIds: data?.details.get(details.id)?.relatedIds ?? [],
      };
      return <TimelineRunDetails runId={details.id} header={header} onOpenElement={onSelect} />;
    },
    [data, teamOf, onSelect],
  );

  if (error) return <ErrorBanner message={error} />;
  if (!data || !scoped) return <LoadingState />;

  // "No observations" is only for a window with no events at all; an element
  // none of the window's runs touched gets the generic empty message.
  const windowEmpty = data.agentRuns.length === 0;

  return (
    <div className="agents-timeline" data-spec-id="SCR-010">
      <AgentsPipelineHeader
        onShowPool={() => setShowPool(!showPool)}
        poolOpen={showPool}
        onOpenQueues={() => setViewMode(QUEUES_INCOMING_VIEW_ID)}
      />
      {truncatedFrom !== null && (
        <div className="agents-timeline-cut-notice" role="status" data-spec-id="WID-139">
          The chosen window is not shown in full: the data starts from {new Date(truncatedFrom).toLocaleString()}.
        </div>
      )}
      <div className="agents-timeline-body" data-spec-id="WID-125">
        <TimelineScreen
          observationWindow={windowEmpty ? observationWindow : undefined}
          windowKey={observationWindow}
          onWindowChange={setWindow}
          agentRuns={scoped.agentRuns}
          roleOrder={roleOrder}
          roleLaneHeader={(role) => <RoleKpis role={role} values={kpiValues} />}
          fullStart={windowStart}
          fullEnd={windowEnd}
          now={windowEnd}
          detailsOf={detailsOf}
          pinnedExtra={pinnedExtra}
        />
        {showPool && <AgentsPipelineSide onClose={() => setShowPool(false)} />}
      </div>
    </div>
  );
}
