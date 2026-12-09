/**
 * @implements CON-015 — the pure resolver half: the single toggled
 * `lifecycle_state` value (FIE-022) a confirmed "Mark obsolete / Restore"
 * writes, for each of the field's three values. Nothing is persisted here.
 */
import { describe, expect, it } from "vitest";
import { resolveObsoleteToggleTarget } from "../breakpointObsoleteToggleOutcome";

describe("obsolete-toggle target (CON-015)", () => {
  it("marks an active breakpoint obsolete", () => {
    expect(resolveObsoleteToggleTarget("active")).toBe("obsolete");
  });

  it("restores an obsolete breakpoint to active", () => {
    expect(resolveObsoleteToggleTarget("obsolete")).toBe("active");
  });

  it("refuses to toggle out of the terminal removed state", () => {
    expect(() => resolveObsoleteToggleTarget("removed")).toThrow(/terminal/);
  });

  it("is reversible and writes nothing but the toggled value", () => {
    const obsolete = resolveObsoleteToggleTarget("active");
    expect(resolveObsoleteToggleTarget(obsolete)).toBe("active");
  });
});
