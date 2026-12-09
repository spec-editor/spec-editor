// The modular shell + plugin UI package split: `AgentsTree.tsx`/
// `OpsTree.tsx` and their pure grouping/filtering helpers (previously
// tested right here) are plugin-owned now, along with the components
// that use them; see the plugin's own test file for their coverage.
// This file now only covers what stayed OSS: the sidebar tab
// persistence/migration and the tab↔view-section sync, against
// throwaway registered sections (the registry itself, not any specific
// real section's content, is what's under test).
import { describe, expect, it } from "vitest";
import { defaultViewForSidebarTab, resolveStoredSidebarTab, sidebarTabForView } from "../model";
import { registerSection } from "@/shell/registry";

function Noop() {
  return null;
}

registerSection({
  id: "spec",
  label: "Spec",
  order: 10,
  views: [
    { id: "diagram", label: "Diagram", tip: "", timeAxis: "design", mediaAxis: "text", component: Noop },
    { id: "trace", label: "Trace map", tip: "", timeAxis: "design", mediaAxis: "image", component: Noop },
  ],
});
registerSection({
  id: "ops",
  label: "Ops",
  order: 30,
  views: [{ id: "pipeline", label: "Pipeline", tip: "", timeAxis: "run", mediaAxis: "image", component: Noop }],
});
registerSection({
  id: "agents",
  label: "Agents",
  order: 20,
  views: [{ id: "agents", label: "Agents", tip: "", timeAxis: "run", mediaAxis: "text", component: Noop }],
});

describe("resolveStoredSidebarTab", () => {
  it("passes through valid (registered) tabs unchanged", () => {
    expect(resolveStoredSidebarTab("spec")).toBe("spec");
    expect(resolveStoredSidebarTab("agents")).toBe("agents");
    expect(resolveStoredSidebarTab("ops")).toBe("ops");
  });

  it("migrates the pre-rename 'reqs' value to 'spec'", () => {
    expect(resolveStoredSidebarTab("reqs")).toBe("spec");
  });

  it("falls back to 'spec' for null or unregistered values", () => {
    expect(resolveStoredSidebarTab(null)).toBe("spec");
    expect(resolveStoredSidebarTab("")).toBe("spec");
    expect(resolveStoredSidebarTab("bogus")).toBe("spec");
  });
});

describe("sidebarTabForView / defaultViewForSidebarTab (view↔section↔tab sync)", () => {
  it("maps every Spec view to the Spec tab", () => {
    expect(sidebarTabForView("diagram")).toBe("spec");
    expect(sidebarTabForView("trace")).toBe("spec");
  });

  it("maps every Ops view to the Ops tab", () => {
    expect(sidebarTabForView("pipeline")).toBe("ops");
  });

  it("maps every Agents view to the Agents tab", () => {
    expect(sidebarTabForView("agents")).toBe("agents");
  });

  it("each tab's default view is its section's first view", () => {
    expect(defaultViewForSidebarTab("spec")).toBe("diagram");
    expect(defaultViewForSidebarTab("ops")).toBe("pipeline");
    expect(defaultViewForSidebarTab("agents")).toBe("agents");
  });

  it("round-trips: sidebarTabForView(defaultViewForSidebarTab(tab)) === tab", () => {
    for (const tab of ["spec", "ops", "agents"]) {
      expect(sidebarTabForView(defaultViewForSidebarTab(tab))).toBe(tab);
    }
  });
});
