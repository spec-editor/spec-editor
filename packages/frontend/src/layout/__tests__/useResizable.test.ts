// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clampWidth, loadStoredWidth, resolveStoredWidth, saveStoredWidth } from "../useResizable";

describe("clampWidth", () => {
  it("passes values already inside the range through unchanged", () => {
    expect(clampWidth(300, 180, 560)).toBe(300);
  });

  it("clamps below min up to min, and above max down to max", () => {
    expect(clampWidth(10, 180, 560)).toBe(180);
    expect(clampWidth(9000, 180, 560)).toBe(560);
  });

  it("falls back to min for NaN/Infinity rather than propagating them", () => {
    expect(clampWidth(NaN, 180, 560)).toBe(180);
    expect(clampWidth(Infinity, 180, 560)).toBe(180);
    expect(clampWidth(-Infinity, 180, 560)).toBe(180);
  });
});

describe("resolveStoredWidth", () => {
  it("parses a valid numeric string and clamps it", () => {
    expect(resolveStoredWidth("420", 260, 180, 560)).toBe(420);
    expect(resolveStoredWidth("999", 260, 180, 560)).toBe(560);
  });

  it("falls back to the (clamped) default for null/empty/non-numeric raw values", () => {
    expect(resolveStoredWidth(null, 260, 180, 560)).toBe(260);
    expect(resolveStoredWidth("", 260, 180, 560)).toBe(260);
    expect(resolveStoredWidth("bogus", 260, 180, 560)).toBe(260);
  });

  it("clamps a default that's itself out of range", () => {
    expect(resolveStoredWidth(null, 10, 180, 560)).toBe(180);
  });
});

describe("loadStoredWidth / saveStoredWidth (SSR-safe persistence)", () => {
  const KEY = "specEditor.panelLeftWidth.test";

  beforeEach(() => {
    window.localStorage.clear();
  });

  it("round-trips a saved width through load", () => {
    saveStoredWidth(KEY, 437);
    expect(loadStoredWidth(KEY, 260, 180, 560)).toBe(437);
  });

  it("rounds the width before persisting", () => {
    saveStoredWidth(KEY, 437.8);
    expect(window.localStorage.getItem(KEY)).toBe("438");
  });

  it("falls back to the clamped default when nothing is persisted yet", () => {
    expect(loadStoredWidth(KEY, 260, 180, 560)).toBe(260);
  });

  it("loadStoredWidth never throws when localStorage.getItem throws", () => {
    const spy = vi.spyOn(window.localStorage, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(loadStoredWidth(KEY, 260, 180, 560)).toBe(260);
    spy.mockRestore();
  });

  it("saveStoredWidth never throws when localStorage.setItem throws", () => {
    const spy = vi.spyOn(window.localStorage, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(() => saveStoredWidth(KEY, 300)).not.toThrow();
    spy.mockRestore();
  });
});

describe("loadStoredWidth (SSR-safe: no window)", () => {
  it("returns the clamped default when window is undefined", () => {
    const originalWindow = globalThis.window;
    // Simulating an SSR environment for this one check.
    delete (globalThis as { window?: unknown }).window;
    try {
      expect(loadStoredWidth("specEditor.panelLeftWidth", 260, 180, 560)).toBe(260);
    } finally {
      globalThis.window = originalWindow;
    }
  });
});
