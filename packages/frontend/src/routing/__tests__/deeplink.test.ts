import { describe, expect, it } from "vitest";
import { parseDeepLinkParams, resolveViewParam } from "../deeplink";

// `?view=<mode>` is trusted and passed through AS-IS (fix, 2026-09-20
// acceptance) — no longer validated against whatever's registered at
// parse time (`isValidViewMode`, phase 11.3a's original behavior).
// Validating here meant a plugin view id ("agents"/"pipeline"/...) was
// silently dropped on every fresh load, since this parses synchronously
// on mount, before the async plugin loader could possibly have
// registered anything. Resolving whether a requested view actually
// exists now happens reactively, downstream, in `pages/index.tsx` — see
// its own doc comment and `shell/pluginLoader.ts`'s `PluginsState`.

describe("parseDeepLinkParams", () => {
  it("no params at all → {viewMode: null, elementId: null}", () => {
    expect(parseDeepLinkParams("")).toEqual({ viewMode: null, elementId: null });
  });

  it("?view=<mode>&element=<id> → that view mode + that id selected (e.g. a plugin's own view)", () => {
    expect(parseDeepLinkParams("?view=reviews&element=SRC-1")).toEqual({
      viewMode: "reviews",
      elementId: "SRC-1",
    });
  });

  it("?element=<id> → that id selected, view mode untouched (null)", () => {
    expect(parseDeepLinkParams("?element=MOD-001")).toEqual({
      viewMode: null,
      elementId: "MOD-001",
    });
  });

  it("unrelated params are ignored", () => {
    expect(parseDeepLinkParams("?foo=bar")).toEqual({ viewMode: null, elementId: null });
  });

  it("works without the leading '?' too (URLSearchParams tolerates it)", () => {
    expect(parseDeepLinkParams("view=reviews&element=SRC-1")).toEqual({
      viewMode: "reviews",
      elementId: "SRC-1",
    });
  });

  it("an empty ?view= value with ?element= present → element selected, view mode untouched", () => {
    expect(parseDeepLinkParams("?view=&element=SRC-1")).toEqual({
      viewMode: null,
      elementId: "SRC-1",
    });
  });

  // ── task 9.1: ?view=<mode> ──────────────────────────────────────────
  it("?view=<mode> alone switches the view, no element selected", () => {
    expect(parseDeepLinkParams("?view=agents")).toEqual({
      viewMode: "agents",
      elementId: null,
    });
  });

  it("?view=<mode>&element=<id> selects the element AND switches the view", () => {
    expect(parseDeepLinkParams("?view=pipeline&element=IMP-1")).toEqual({
      viewMode: "pipeline",
      elementId: "IMP-1",
    });
  });

  it("an unrecognized ?view= value is trusted and passed through unvalidated", () => {
    expect(parseDeepLinkParams("?view=bogus")).toEqual({ viewMode: "bogus", elementId: null });
    expect(parseDeepLinkParams("?view=bogus&element=MOD-001")).toEqual({
      viewMode: "bogus",
      elementId: "MOD-001",
    });
  });

  it("an empty ?view= value is treated as absent", () => {
    expect(parseDeepLinkParams("?view=")).toEqual({ viewMode: null, elementId: null });
  });
});

describe("resolveViewParam", () => {
  const known = ["inbox", "incident"];
  it("resolves a known id", () => {
    expect(resolveViewParam("incident", known)).toEqual({ kind: "known", viewMode: "incident" });
  });
  it("reports an unknown id explicitly", () => {
    expect(resolveViewParam("bogus", known)).toEqual({ kind: "unknown", requested: "bogus" });
  });
  it("treats empty/missing as absent", () => {
    expect(resolveViewParam("", known)).toEqual({ kind: "absent" });
    expect(resolveViewParam(null, known)).toEqual({ kind: "absent" });
  });
});
