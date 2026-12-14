import { describe, expect, it } from "vitest";
import { legendEntries, uiText } from "@/config/uiPresentation";
import {
  DEPLOY_CAPSULE_COLOR,
  DEPLOY_UNCONFIRMED_CAPSULE_COLOR,
  RUN_ABORTED_CAPSULE_COLOR,
  RUN_ABORTED_LEGEND_KEY,
  RUN_LOST_CAPSULE_COLOR,
  RUN_LOST_LEGEND_KEY,
  agentRunLegendKey,
  agentRunOutcomeColor,
  deployCapsuleColor,
  deployLegendKey,
  incidentLegendKey,
  incidentPhaseColor,
} from "../capsuleColors";

describe("incidentPhaseColor", () => {
  it("maps the delivery's own source phases to distinct status colors", () => {
    // The vocabulary is `SourcePhase` (src/delivery/analysis_retry.py), not a
    // phase naming invented for the Timeline.
    expect(incidentPhaseColor("incoming")).toBe("var(--error)");
    expect(incidentPhaseColor("analysis")).toBe("var(--error)");
    expect(incidentPhaseColor("planned")).toBe("var(--error)");
    expect(incidentPhaseColor("in_progress")).toBe("var(--warning)");
    expect(incidentPhaseColor("testing")).toBe("var(--warning)");
    expect(incidentPhaseColor("tested")).toBe("var(--warning)");
    expect(incidentPhaseColor("confirmed")).toBe("var(--success)");
    expect(incidentPhaseColor("released")).toBe("var(--success)");
    expect(incidentPhaseColor("closed")).toBe("var(--success)");
  });

  it("colors a blocked incident as unresolved, not as work in progress", () => {
    expect(incidentPhaseColor("blocked")).toBe("var(--error)");
  });

  it("also colors the element statuses a source carries outside the phases", () => {
    expect(incidentPhaseColor("draft")).toBe("var(--error)");
    expect(incidentPhaseColor("reviewed")).toBe("var(--error)");
    expect(incidentPhaseColor("deprecated")).toBe("var(--success)");
  });

  it("is case-insensitive", () => {
    expect(incidentPhaseColor("RELEASED")).toBe("var(--success)");
  });

  it("falls back to the open/error color for an unrecognized phase", () => {
    expect(incidentPhaseColor("unknown-phase")).toBe("var(--error)");
  });
});

describe("status palette", () => {
  it("status palette has tested distinct from confirmed, confirmed takes success", () => {
    expect(incidentPhaseColor("confirmed")).toBe("var(--success)");
    expect(incidentPhaseColor("tested")).not.toBe(incidentPhaseColor("confirmed"));
    expect(incidentLegendKey("tested")).not.toBe(incidentLegendKey("confirmed"));
  });
});

describe("incidentLegendKey", () => {
  it("explains every phase under the legend entry of the colour it is drawn in", () => {
    expect(incidentLegendKey("incoming")).toBe("incident:open");
    expect(incidentLegendKey("blocked")).toBe("incident:open");
    expect(incidentLegendKey("in_progress")).toBe("incident:mitigating");
    expect(incidentLegendKey("tested")).toBe("incident:mitigating");
    expect(incidentLegendKey("confirmed")).toBe("incident:resolved");
    expect(incidentLegendKey("released")).toBe("incident:resolved");
    expect(incidentLegendKey("closed")).toBe("incident:resolved");
  });
});

describe("agentRunOutcomeColor", () => {
  it("colors success and failed distinctly", () => {
    expect(agentRunOutcomeColor("success")).toBe("var(--success)");
    expect(agentRunOutcomeColor("failed")).toBe("var(--error)");
  });

  it("colors any stopped_* outcome as warning by prefix, not by exact match", () => {
    expect(agentRunOutcomeColor("stopped_stall")).toBe("var(--warning)");
    expect(agentRunOutcomeColor("stopped_repeat")).toBe("var(--warning)");
    expect(agentRunOutcomeColor("stopped_something_new")).toBe("var(--warning)");
  });

  it("treats error_max_turns as a failure", () => {
    expect(agentRunOutcomeColor("error_max_turns")).toBe("var(--error)");
  });

  // @implements WID-037
  it("styles aborted and lost outcomes distinctly from running and other outcomes", () => {
    expect(agentRunOutcomeColor("aborted")).toBe(RUN_ABORTED_CAPSULE_COLOR);
    expect(agentRunOutcomeColor("ABORTED")).toBe("var(--run-aborted)");
    expect(agentRunOutcomeColor("lost")).toBe(RUN_LOST_CAPSULE_COLOR);
    expect(agentRunOutcomeColor("LOST")).toBe("var(--run-lost)");

    const colors = [
      agentRunOutcomeColor("success"),
      agentRunOutcomeColor("failed"),
      agentRunOutcomeColor("stopped_stall"),
      agentRunOutcomeColor("aborted"),
      agentRunOutcomeColor("lost"),
      agentRunOutcomeColor("running"),
    ];
    expect(new Set(colors).size).toBe(colors.length);
  });

  it("falls back to a neutral color for an unrecognized outcome", () => {
    expect(agentRunOutcomeColor("mystery")).toBe("var(--text-muted)");
  });
});

// @implements WID-037
// @implements REQ-056
describe("agentRunLegendKey", () => {
  it("maps aborted, lost and other outcomes to matching timeline legend entries and colors", () => {
    expect(agentRunLegendKey("success")).toBe("run:success");
    expect(agentRunLegendKey("failed")).toBe("run:failed");
    expect(agentRunLegendKey("error_max_turns")).toBe("run:failed");
    expect(agentRunLegendKey("stopped_stall")).toBe("run:stopped");
    expect(agentRunLegendKey("aborted")).toBe(RUN_ABORTED_LEGEND_KEY);
    expect(agentRunLegendKey("ABORTED")).toBe("run:aborted");
    expect(agentRunLegendKey("lost")).toBe(RUN_LOST_LEGEND_KEY);
    expect(agentRunLegendKey("LOST")).toBe("run:lost");
    expect(agentRunLegendKey("mystery")).toBe("run:unknown");

    for (const outcome of ["success", "failed", "stopped_stall", "aborted", "lost", "mystery"]) {
      const key = agentRunLegendKey(outcome);
      const entries = legendEntries("timeline", [key]);
      expect(entries, `missing timeline legend entry for ${outcome} -> ${key}`).toHaveLength(1);
      expect(entries[0].color).toBe(agentRunOutcomeColor(outcome));
    }
  });
});

describe("deployCapsuleColor", () => {
  it("paints a deploy with a confirmed build in the plain deploy color", () => {
    expect(deployCapsuleColor(false)).toBe(DEPLOY_CAPSULE_COLOR);
    expect(DEPLOY_CAPSULE_COLOR).toBe("var(--accent)");
  });

  it("paints a deploy whose build was never confirmed in warning instead", () => {
    expect(deployCapsuleColor(true)).toBe(DEPLOY_UNCONFIRMED_CAPSULE_COLOR);
    expect(DEPLOY_UNCONFIRMED_CAPSULE_COLOR).toBe("var(--warning)");
  });
});

describe("deployLegendKey", () => {
  it("explains each deploy under the legend entry of the colour it is drawn in", () => {
    expect(deployLegendKey(false)).toBe("deploy");
    expect(deployLegendKey(true)).toBe("deploy:unconfirmed");
  });
});

describe("CON-208 status wording names tested and defines tested and confirmed", () => {
  it.each(["dashReviewedTip", "metricsCoverageTip", "graphOnlyUncoveredTip"])("%s", (key) => {
    const tip = uiText(key);
    expect(tip).toContain("tested");
    expect(tip).toContain("Tested means acceptance criteria passed");
    expect(tip).toContain("confirmed means seen working live");
  });
});
