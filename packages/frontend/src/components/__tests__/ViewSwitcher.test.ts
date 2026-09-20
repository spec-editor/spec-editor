// @vitest-environment jsdom
// (only the "last-used view per section" describe below needs `window`/
// `localStorage` — see `Tooltip.test.tsx` for the same per-file opt-in.)
//
// Phase 11.3a (modular shell + Pro UI package): sections/views are no
// longer a hardcoded `VIEW_SECTIONS` array — they're whatever
// `shell/registry.ts` has registered. This file registers its own
// throwaway sections (rather than depending on the shell's real Spec
// section or a Pro bundle's Agents/Ops) so it keeps testing the GENERIC
// registry-driven mechanism in isolation, robust to future changes in
// what the real Spec section contains.
import { beforeEach, describe, expect, it } from "vitest";
import {
  defaultViewForSection,
  isValidViewMode,
  lastOrDefaultViewForSection,
  loadLastViewBySection,
  resolveStoredViewMode,
  saveLastViewForSection,
  sectionOfView,
} from "../ViewSwitcher";
import { registerSection } from "@/shell/registry";

function Noop() {
  return null;
}

registerSection({
  id: "alpha",
  label: "Alpha",
  order: 1,
  views: [
    { id: "a1", label: "A1", tip: "", component: Noop },
    { id: "a2", label: "A2", tip: "", component: Noop },
  ],
});
registerSection({
  id: "beta",
  label: "Beta",
  order: 2,
  views: [{ id: "b1", label: "B1", tip: "", component: Noop }],
});

describe("resolveStoredViewMode", () => {
  it("migrates the old 'graph' value to 'trace'", () => {
    expect(resolveStoredViewMode("graph")).toBe("trace");
  });

  it("passes through registered view ids unchanged", () => {
    expect(resolveStoredViewMode("a1")).toBe("a1");
    expect(resolveStoredViewMode("a2")).toBe("a2");
    expect(resolveStoredViewMode("b1")).toBe("b1");
  });

  it("passes through a NOT-(yet)-registered id unchanged too — fix, 2026-09-20 acceptance: a Pro view id persisted from a session where that plugin loaded must not be reset to 'diagram' just because the plugin hasn't loaded back in YET on this call (`pages/index.tsx` resolves that reactively against the live registry once loading settles, not here)", () => {
    expect(resolveStoredViewMode("bogus")).toBe("bogus");
    expect(resolveStoredViewMode("pipeline")).toBe("pipeline");
  });

  it("falls back to 'diagram' only for null or empty storage", () => {
    expect(resolveStoredViewMode(null)).toBe("diagram");
    expect(resolveStoredViewMode("")).toBe("diagram");
  });
});

describe("isValidViewMode", () => {
  it("accepts every registered view id", () => {
    for (const mode of ["a1", "a2", "b1"]) {
      expect(isValidViewMode(mode)).toBe(true);
    }
  });

  it("rejects null, undefined, and unregistered strings", () => {
    expect(isValidViewMode(null)).toBe(false);
    expect(isValidViewMode(undefined)).toBe(false);
    expect(isValidViewMode("")).toBe(false);
    expect(isValidViewMode("graph")).toBe(false); // old pre-migration value — not valid raw input
    expect(isValidViewMode("bogus")).toBe(false);
  });
});

describe("sectionOfView / defaultViewForSection", () => {
  it("sectionOfView maps each view to its registered section", () => {
    expect(sectionOfView("a1")).toBe("alpha");
    expect(sectionOfView("a2")).toBe("alpha");
    expect(sectionOfView("b1")).toBe("beta");
  });

  it("falls back to the first registered section for an unknown view", () => {
    expect(sectionOfView("nope")).toBe("alpha");
  });

  it("defaultViewForSection returns each section's first-listed view", () => {
    expect(defaultViewForSection("alpha")).toBe("a1");
    expect(defaultViewForSection("beta")).toBe("b1");
  });
});

describe("last-used view per section (specEditor.lastViewBySection)", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it("loadLastViewBySection returns {} when nothing is persisted", () => {
    expect(loadLastViewBySection()).toEqual({});
  });

  it("loadLastViewBySection tolerates corrupt JSON", () => {
    window.localStorage.setItem("specEditor.lastViewBySection", "{not json");
    expect(loadLastViewBySection()).toEqual({});
  });

  it("saveLastViewForSection persists one section without clobbering another", () => {
    saveLastViewForSection("alpha", "a2");
    saveLastViewForSection("beta", "b1");
    expect(loadLastViewBySection()).toEqual({ alpha: "a2", beta: "b1" });
  });

  it("lastOrDefaultViewForSection prefers the persisted last-used view", () => {
    saveLastViewForSection("alpha", "a2");
    expect(lastOrDefaultViewForSection("alpha")).toBe("a2");
  });

  it("lastOrDefaultViewForSection falls back to the section default when nothing is persisted", () => {
    expect(lastOrDefaultViewForSection("beta")).toBe("b1");
  });

  it("lastOrDefaultViewForSection ignores a persisted view that no longer belongs to that section", () => {
    // Simulate a stale/foreign value written under a different app shape.
    window.localStorage.setItem("specEditor.lastViewBySection", JSON.stringify({ alpha: "b1" }));
    expect(lastOrDefaultViewForSection("alpha")).toBe("a1");
  });
});
