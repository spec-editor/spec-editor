/**
 * @implements CON-005 — the trigger module's own pure functions, tested in
 * isolation from any surface that renders them: the label resolver
 * (`lifecycleToggleLabel`, re-exported from `breakpointRemoval`), the toggle
 * target it flips to (`toggledLifecycleState`), the request one activation
 * builds (`obsoleteToggleRequest`) and the confirmation copy
 * (`obsoleteToggleConfirmation`). None of these write anything — `nothing
 * here calls it` is the module's own contract — so every assertion here is
 * about the value returned, never about persistence.
 *
 * The DOM-level "which surface renders which label" and "one activation
 * dispatches one request" behaviours are `components/breakpoints/__tests__/
 * obsoleteToggleTrigger.test.tsx`'s job; this file is the pure layer under it.
 */
import { describe, expect, it } from "vitest";
import {
  obsoleteToggleConfirmation,
  obsoleteToggleRequest,
  toggledLifecycleState,
  type ObsoleteToggleSurface,
} from "../breakpointObsoleteToggle";
import { lifecycleToggleLabel, type BreakpointSummary } from "../breakpointRemoval";

function breakpoint(lifecycleState: "active" | "obsolete", title = "Checkout total is wrong"): BreakpointSummary {
  return { id: "BP-7", title, lifecycleState };
}

describe("lifecycleToggleLabel (CON-005)", () => {
  it("reads 'Mark obsolete' for an active breakpoint and 'Restore' for an obsolete one", () => {
    expect(lifecycleToggleLabel("active")).toBe("Mark obsolete");
    expect(lifecycleToggleLabel("obsolete")).toBe("Restore");
  });

  it("is a pure function of the state alone: same input, same output, no arguments held onto", () => {
    for (const state of ["active", "obsolete"] as const) {
      const first = lifecycleToggleLabel(state);
      const second = lifecycleToggleLabel(state);
      expect(second).toBe(first);
    }
  });
});

describe("toggledLifecycleState (CON-005)", () => {
  it("flips active to obsolete and obsolete to active", () => {
    expect(toggledLifecycleState("active")).toBe("obsolete");
    expect(toggledLifecycleState("obsolete")).toBe("active");
  });

  it("is reversible: toggling twice returns the original state", () => {
    for (const state of ["active", "obsolete"] as const) {
      expect(toggledLifecycleState(toggledLifecycleState(state))).toBe(state);
    }
  });

  it("is pure: repeated calls with the same input never differ and never throw", () => {
    for (const state of ["active", "obsolete"] as const) {
      const results = [toggledLifecycleState(state), toggledLifecycleState(state), toggledLifecycleState(state)];
      expect(new Set(results).size).toBe(1);
    }
  });
});

describe("obsoleteToggleRequest (CON-005)", () => {
  for (const surface of ["card-menu", "inspector"] as ObsoleteToggleSurface[]) {
    for (const state of ["active", "obsolete"] as const) {
      it(`builds one request for the ${surface} surface from an ${state} breakpoint, writing nothing`, () => {
        const bp = breakpoint(state);
        const request = obsoleteToggleRequest(bp, surface, null);

        expect(request).toEqual({
          breakpointId: bp.id,
          currentState: state,
          targetState: state === "active" ? "obsolete" : "active",
          surface,
          trigger: null,
        });
      });
    }
  }

  it("carries the exact trigger element it was given, without touching it", () => {
    const trigger = { focus: () => undefined } as unknown as HTMLElement;
    const request = obsoleteToggleRequest(breakpoint("active"), "card-menu", trigger);
    expect(request.trigger).toBe(trigger);
  });
});

describe("obsoleteToggleConfirmation (CON-005)", () => {
  it("names the breakpoint and defaults focus to Cancel for a Mark-obsolete confirmation", () => {
    const copy = obsoleteToggleConfirmation(breakpoint("active", "Checkout total is wrong"));

    expect(copy.title).toBe("Mark obsolete breakpoint?");
    expect(copy.body).toContain("Checkout total is wrong");
    expect(copy.body).toContain("marked obsolete");
    expect(copy.confirmLabel).toBe("Mark obsolete");
    expect(copy.cancelLabel).toBe("Cancel");
    expect(copy.defaultFocus).toBe("cancel");
  });

  it("names the breakpoint and defaults focus to Cancel for a Restore confirmation", () => {
    const copy = obsoleteToggleConfirmation(breakpoint("obsolete", "Checkout total is wrong"));

    expect(copy.title).toBe("Restore breakpoint?");
    expect(copy.body).toContain("Checkout total is wrong");
    expect(copy.body).toContain("restored to active");
    expect(copy.confirmLabel).toBe("Restore");
    expect(copy.cancelLabel).toBe("Cancel");
    expect(copy.defaultFocus).toBe("cancel");
  });

  it("resolves from the CURRENT state only, not from any state held between calls", () => {
    const bp = breakpoint("active", "Same breakpoint");
    const first = obsoleteToggleConfirmation(bp);
    const second = obsoleteToggleConfirmation({ ...bp, lifecycleState: "obsolete" });

    expect(first.confirmLabel).toBe("Mark obsolete");
    expect(second.confirmLabel).toBe("Restore");
    // Calling it again with the original state gives the original copy back.
    expect(obsoleteToggleConfirmation(bp)).toEqual(first);
  });
});
