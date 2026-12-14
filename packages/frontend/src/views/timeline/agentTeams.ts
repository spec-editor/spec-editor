"use client";

/**
 * @implements WID-112
 * @implements REQ-507
 *
 * Team grouping of the Agents timeline: roles are grouped by the `team` of
 * their role in agents.yaml — product team, project team — and a role without
 * a team goes to «other». The header renders the groups in this order and the
 * lanes (WID-038) follow the same order through `laneOrder`.
 */
import { REGISTRY_JOURNAL_KINDS, useTool } from "@/components/AppBar/pipelineData";

export interface AgentTeamGroup {
  key: string;
  label: string;
  roles: string[];
}

export const OTHER_TEAM = "other";
const TEAM_LABELS: Record<string, string> = { product: "Product team", project: "Project team", [OTHER_TEAM]: "Other" };
const TEAM_ORDER = ["product", "project"];

/** Groups `roles` by `teamOf(role)`: product, project, other teams, then any
 * further named team; empty groups are dropped, role order inside is kept. */
export function groupAgentsByTeam(roles: readonly string[], teamOf: (role: string) => string | undefined | null): AgentTeamGroup[] {
  const byTeam = new Map<string, string[]>();
  for (const role of roles) {
    const team = (teamOf(role) ?? "").trim() || OTHER_TEAM;
    byTeam.set(team, [...(byTeam.get(team) ?? []), role]);
  }
  const keys = [...byTeam.keys()].sort((a, b) => {
    const rank = (k: string) => (TEAM_ORDER.includes(k) ? TEAM_ORDER.indexOf(k) : k === OTHER_TEAM ? 1000 : TEAM_ORDER.length);
    return rank(a) - rank(b);
  });
  return keys.map((key) => ({ key, label: TEAM_LABELS[key] ?? `${key} team`, roles: byTeam.get(key)! }));
}

/** Lane order that follows the header: the groups' roles, flattened. */
export function laneOrder(groups: readonly AgentTeamGroup[]): string[] {
  return groups.flatMap((g) => g.roles);
}

function nonEmpty(v: unknown): string | undefined {
  return typeof v === "string" && v.trim() ? v.trim() : undefined;
}

/**
 * Builds an agent key / role → team map from `registry_get(fields="timeline")` rows.
 * Composed agents without their own `team` inherit the team of their base `source_role`
 * (or `role`), falling back to `undefined` («other») when the base role has no team either.
 */
export function buildAgentTeamMap(agents: readonly Record<string, unknown>[]): Map<string, string> {
  const teams = new Map<string, string>();
  for (const a of agents) {
    if (a.composed === true) continue;
    const team = nonEmpty(a.team);
    if (!team) continue;
    for (const k of [nonEmpty(a.key), nonEmpty(a.role)]) {
      if (k && !teams.has(k)) teams.set(k, team);
    }
  }
  for (const a of agents) {
    if (a.composed !== true) continue;
    const team = nonEmpty(a.team);
    if (!team) continue;
    const target = nonEmpty(a.key) ?? nonEmpty(a.role);
    if (target && !teams.has(target)) teams.set(target, team);
  }
  let changed = true;
  while (changed) {
    changed = false;
    for (const a of agents) {
      if (nonEmpty(a.team)) continue;
      const key = nonEmpty(a.key);
      const role = nonEmpty(a.role);
      const target = key ?? role;
      if (!target || teams.has(target)) continue;
      const sourceRole = nonEmpty(a.source_role);
      const inherited =
        (sourceRole ? teams.get(sourceRole) : undefined) ??
        (role ? teams.get(role) : undefined);
      if (inherited) {
        teams.set(target, inherited);
        changed = true;
      }
    }
  }
  return teams;
}

/** role (or agent key) → team, from the registry. */
export function useAgentTeams(): (role: string) => string | undefined {
  const registry = useTool("registry_get", { fields: "timeline" }, true, 0, REGISTRY_JOURNAL_KINDS);
  const teams =
    registry.state === "ok" && Array.isArray(registry.data.agents)
      ? buildAgentTeamMap(registry.data.agents as Record<string, unknown>[])
      : new Map<string, string>();
  return (role) => teams.get(role);
}
