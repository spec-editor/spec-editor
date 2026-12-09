import { describe, expect, it } from "vitest";
import { viewHasOwnInspector } from "../inspectorPolicy";
import { registerSection } from "@/shell/registry";

function Noop() {
  return null;
}

// `viewHasOwnInspector` is now a thin lookup into whatever's registered
// (phase 11.3a: it used to hardcode a `Set<ViewMode>` of plugin view ids,
// which this OSS test can no longer assert about directly — plugin views are
// registered at runtime by a bundle this test never loads). Register a
// throwaway section with one view of each kind instead, exercising the
// exact same lookup real sections use.
registerSection({
  id: "__test-inspector-policy__",
  label: "Test",
  order: 999,
  views: [
    { id: "__no-own-inspector__", label: "No own inspector", tip: "", timeAxis: "design", mediaAxis: "text", component: Noop },
    { id: "__own-inspector__", label: "Own inspector", tip: "", timeAxis: "design", mediaAxis: "text", component: Noop, ownInspector: true },
  ],
});

describe("viewHasOwnInspector", () => {
  it("is false for a registered view that didn't opt in", () => {
    expect(viewHasOwnInspector("__no-own-inspector__")).toBe(false);
  });

  it("is true for a registered view with `ownInspector: true`", () => {
    expect(viewHasOwnInspector("__own-inspector__")).toBe(true);
  });

  it("is false for an unregistered view id (unloaded plugin, stale deep link, ...)", () => {
    expect(viewHasOwnInspector("__not-registered__")).toBe(false);
  });
});
