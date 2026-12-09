import { describe, expect, it } from "vitest";
import { installShellGlobal } from "../shellGlobal";
import { applyProfile, deriveProfiles } from "@/graph/profile";
import { chainOrder } from "@/graph/chainOrder";
import { GraphCanvas } from "@/components/graph/GraphCanvas";

describe("shell.ui.graph profile helpers", () => {
  it("exposes the core pipeline's own deriveProfiles and keeps GraphCanvas in shell.ui", () => {
    const shell = installShellGlobal();
    expect(shell.ui.graph.deriveProfiles).toBe(deriveProfiles);
    expect(shell.ui.graph.applyProfile).toBe(applyProfile);
    expect(shell.ui.graph.chainOrder).toBe(chainOrder);
    expect(shell.ui.GraphCanvas).toBe(GraphCanvas);
  });
});
