/**
 * @implements WID-112
 */
import { describe, expect, it } from "vitest";
import { groupAgentsByTeam, laneOrder } from "../agentTeams";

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
});
