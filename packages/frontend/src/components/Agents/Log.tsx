"use client";

/**
 * @implements WID-067
 * @implements WID-034
 *
 * Reusable agent activity log — the live-stream chrome (agent/level filters,
 * scroll-to-bottom-unless-scrolled-up) wrapped around the existing feed
 * renderer (`AgentActivityFeed`, WID-050/SCR-014). Both the Agents section's
 * own inspector and the Workspace agents tab (WID-067) render this same
 * component against the same `useAgentActivityStream` source
 * (`shell/agentActivityStream.ts`) instead of each keeping its own copy of
 * the log: `AgentsLog` only adds filtering and picks which agent's entries
 * to hand to `AgentActivityFeed`, which still owns all entry rendering and
 * scroll behavior.
 */
import { useMemo, useState } from "react";
import { AgentActivityFeed, TYPE_LABEL } from "@/components/AgentActivityFeed";
import { EmptyState } from "@/components/ui";
import type { ActivityEntry } from "@/domain/agent-activity";
import { useAgentActivityStream, type AgentActivityStreamState } from "@/shell/agentActivityStream";
import { LlmRuns } from "./LlmRuns";
import { uiText } from "@/config/uiPresentation";

export type ActivityLevel = ActivityEntry["type"];

const LEVELS = Object.keys(TYPE_LABEL) as ActivityLevel[];

export interface AgentsLogProps {
  /** Same store/SSE channel the Agents section reads from; overridable so
   * a caller (or a test) can supply a different or fixed source. */
  useSource?: () => AgentActivityStreamState;
  /** Agent id to preselect, or `null` for "all agents" (default). */
  initialAgentFilter?: string | null;
  /** Record level (entry type) to preselect, or `null` for "all levels". */
  initialLevelFilter?: ActivityLevel | null;
  className?: string;
}

export function AgentsLog({
  useSource = useAgentActivityStream,
  initialAgentFilter = null,
  initialLevelFilter = null,
  className,
}: AgentsLogProps) {
  const { agents, entriesByAgent } = useSource();
  const [agentFilter, setAgentFilter] = useState<string | null>(initialAgentFilter);
  const [levelFilter, setLevelFilter] = useState<ActivityLevel | null>(initialLevelFilter);

  const entries = useMemo<ActivityEntry[]>(() => {
    const pools = agentFilter ? [entriesByAgent[agentFilter] ?? []] : Object.values(entriesByAgent);
    const merged = pools.flat().slice().sort((a, b) => a.timestamp.localeCompare(b.timestamp));
    return levelFilter ? merged.filter((entry) => entry.type === levelFilter) : merged;
  }, [entriesByAgent, agentFilter, levelFilter]);

  return (
    <div className={`agents-log ${className || ""}`} data-spec-id="WID-067" data-testid="agents-log">
      <div className="agents-log-filters">
        <label className="agents-log-filter">
          {uiText("logAgent")}
          <select
            value={agentFilter ?? ""}
            onChange={(e) => setAgentFilter(e.target.value || null)}
            data-testid="agents-log-agent-filter"
          >
            <option value="">{uiText("logAllAgents")}</option>
            {agents.map((agent) => (
              <option key={agent} value={agent}>
                {agent}
              </option>
            ))}
          </select>
        </label>
        <label className="agents-log-filter">
          {uiText("logLevel")}
          <select
            value={levelFilter ?? ""}
            onChange={(e) => setLevelFilter((e.target.value || null) as ActivityLevel | null)}
            data-testid="agents-log-level-filter"
          >
            <option value="">{uiText("logAllLevels")}</option>
            {LEVELS.map((level) => (
              <option key={level} value={level}>
                {TYPE_LABEL[level]}
              </option>
            ))}
          </select>
        </label>
      </div>
      {agentFilter && <LlmRuns agent={agentFilter} />}
      {entries.length === 0 ? (
        <EmptyState message={uiText("activityEmpty")} />
      ) : (
        <AgentActivityFeed agentId={agentFilter ?? "all"} entries={entries} stickToBottomOnly />
      )}
    </div>
  );
}
