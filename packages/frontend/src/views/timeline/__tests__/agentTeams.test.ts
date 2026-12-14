/**
 * @implements WID-112
 */
import { describe, expect, it } from "vitest";
import { buildAgentTeamMap, groupAgentsByTeam, laneOrder } from "../agentTeams";

const TEAMS: Record<string, string> = { "product-mgr": "product", analyst: "product", validator: "product", "project-mgr": "project", coder: "project", qa: "project", devops: "project" };

describe("header grouping", () => {
  it("groups roles by team: product, project, then other", () => {
    const groups = groupAgentsByTeam(["coder", "analyst", "stray", "project-mgr", "product-mgr"], (r) => TEAMS[r]);
    expect(groups.map((g) => g.key)).toEqual(["product", "project", "other"]);
    expect(groups.map((g) => g.label)).toEqual(["Product team", "Project team", "Other"]);
    expect(groups[0].roles).toEqual(["analyst", "product-mgr"]);
    expect(groups[1].roles).toEqual(["coder", "project-mgr"]);
  });

  it("puts a role without a team into «other»", () => {
    const groups = groupAgentsByTeam(["ghost"], () => undefined);
    expect(groups).toEqual([{ key: "other", label: "Other", roles: ["ghost"] }]);
  });

  it("lane order follows the header order", () => {
    const groups = groupAgentsByTeam(["qa", "ghost", "validator"], (r) => TEAMS[r]);
    expect(laneOrder(groups)).toEqual(["validator", "qa", "ghost"]);
  });

  it("places a composed agent without a team under its base role team and falls back to «other» when the base role has none", () => {
    const teams = buildAgentTeamMap([
      { key: "devops-1", role: "devops", team: "", composed: true, source_role: "devops" },
      { key: "devops", role: "devops", team: "project", composed: false, source_role: null },
      { key: "developer-1", role: "developer", team: "", composed: true, source_role: "developer" },
    ]);
    const groups = groupAgentsByTeam(["devops", "devops-1", "developer-1"], (r) => teams.get(r));
    expect(groups).toEqual([
      { key: "project", label: "Project team", roles: ["devops", "devops-1"] },
      { key: "other", label: "Other", roles: ["developer-1"] },
    ]);
    expect(laneOrder(groups)).toEqual(["devops", "devops-1", "developer-1"]);
  });
});
