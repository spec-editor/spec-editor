/**
 * @implements CON-011 — the two clauses the Breakpoint Inspector (WID-020)
 * and the address bar own: a confirmed removal closes the inspector showing
 * that breakpoint and clears `?breakpoint=<id>` in place (no navigation, so
 * no navigation error), and the far end of the same link — a removed record
 * is recognised as removed, which is what puts the inspector into its
 * read-only state instead of a 404, with every mutating control disabled and
 * nothing anywhere offering to restore it.
 */
import { describe, expect, it } from "vitest";
import {
  BREAKPOINT_DEEP_LINK_PARAM,
  BREAKPOINT_REMOVED_HEADING,
  BREAKPOINT_REMOVED_NOTE,
  READ_ONLY_TIP,
  applyRemovalToInspector,
  breakpointFromSearch,
  clearBreakpointDeepLink,
  isRemovedBreakpoint,
  readOnlyControlProps,
  searchWithoutBreakpoint,
  type DeepLinkWindow,
} from "../breakpointRemovedState";
import { removeConfirmation, type BreakpointSummary } from "../breakpointRemoval";

/** A location/history pair that records what was replaced, so the "in place,
 * no navigation" half of the clause is observable without a browser. */
function fakeWindow(search: string, pathname = "/", hash = "") {
  const calls: { state: unknown; url: string }[] = [];
  const win = {
    location: { pathname, search, hash },
    history: {
      state: { scroll: 1 },
      replaceState(state: unknown, _title: string, url: string) {
        calls.push({ state, url });
        const [path, next = ""] = String(url).split("?");
        win.location.pathname = path.split("#")[0];
        win.location.search = next ? `?${next.split("#")[0]}` : "";
      },
      // `pushState` is deliberately absent from `DeepLinkWindow`; a call to
      // it would be a navigation, which this clause forbids.
    },
  } as unknown as DeepLinkWindow & { location: { search: string; pathname: string; hash: string } };
  return { win, calls };
}

describe("the removed breakpoint's deep link (CON-011)", () => {
  it("reads the breakpoint a link names, and nothing else", () => {
    expect(BREAKPOINT_DEEP_LINK_PARAM).toBe("breakpoint");
    expect(breakpointFromSearch("?view=pipeline&breakpoint=BP-7")).toBe("BP-7");
    expect(breakpointFromSearch("?view=pipeline")).toBeNull();
    expect(breakpointFromSearch("?breakpoint=")).toBeNull();
    expect(breakpointFromSearch("")).toBeNull();
    // The shell router's generic element link is a different parameter with
    // a different owner.
    expect(breakpointFromSearch("?element=BP-7")).toBeNull();
  });

  it("drops only this breakpoint's link, keeping every other parameter", () => {
    expect(searchWithoutBreakpoint("?view=pipeline&breakpoint=BP-7&tab=stand", "BP-7")).toBe(
      "?view=pipeline&tab=stand",
    );
    expect(searchWithoutBreakpoint("?breakpoint=BP-7", "BP-7")).toBe("");
    // A link to some OTHER breakpoint is left alone.
    expect(searchWithoutBreakpoint("?breakpoint=BP-9", "BP-7")).toBe("?breakpoint=BP-9");
    expect(searchWithoutBreakpoint("?view=pipeline", "BP-7")).toBe("?view=pipeline");
  });

  it("clears it in place — replaceState, same entry, hash and path kept", () => {
    const { win, calls } = fakeWindow("?view=pipeline&breakpoint=BP-7", "/board", "#candidates");

    clearBreakpointDeepLink("BP-7", win);

    expect(calls).toEqual([{ state: { scroll: 1 }, url: "/board?view=pipeline#candidates" }]);
    expect(breakpointFromSearch(win.location.search)).toBeNull();
  });

  it("does not touch the URL when it names no such link", () => {
    const { win, calls } = fakeWindow("?view=pipeline&breakpoint=BP-9");

    clearBreakpointDeepLink("BP-7", win);

    expect(calls).toEqual([]);
    expect(win.location.search).toBe("?view=pipeline&breakpoint=BP-9");
  });

  it("survives a host without a usable History API", () => {
    expect(() => clearBreakpointDeepLink("BP-7", null)).not.toThrow();
    expect(() =>
      clearBreakpointDeepLink("BP-7", { location: { pathname: "/", search: "?breakpoint=BP-7", hash: "" } } as never),
    ).not.toThrow();
  });
});

describe("the inspector after a confirmed removal (CON-011)", () => {
  it("closes the inspector showing it and clears its link", () => {
    const { win } = fakeWindow("?view=pipeline&breakpoint=BP-7");

    const outcome = applyRemovalToInspector("BP-7", "BP-7", win);

    expect(outcome).toEqual({ openBreakpointId: null, closed: true, deepLinkCleared: true });
    expect(win.location.search).toBe("?view=pipeline");
  });

  it("leaves an inspector open on a different breakpoint alone", () => {
    const { win, calls } = fakeWindow("?view=pipeline&breakpoint=BP-9");

    const outcome = applyRemovalToInspector("BP-9", "BP-7", win);

    expect(outcome).toEqual({ openBreakpointId: "BP-9", closed: false, deepLinkCleared: false });
    expect(calls).toEqual([]);
  });

  it("clears a link to a breakpoint removed from elsewhere on the board", () => {
    // Nothing is open; the URL still names the breakpoint whose card was
    // just removed from its column, so the link goes with it.
    const { win } = fakeWindow("?breakpoint=BP-7");

    const outcome = applyRemovalToInspector(null, "BP-7", win);

    expect(outcome).toEqual({ openBreakpointId: null, closed: false, deepLinkCleared: true });
    expect(win.location.search).toBe("");
  });
});

describe("the read-only removed state (CON-011)", () => {
  it("recognises the terminal lifecycle value, and only it", () => {
    expect(isRemovedBreakpoint("removed")).toBe(true);
    expect(isRemovedBreakpoint("active")).toBe(false);
    expect(isRemovedBreakpoint("obsolete")).toBe(false);
  });

  it("says what happened and that the record is still here", () => {
    expect(BREAKPOINT_REMOVED_HEADING).toBe("This breakpoint was removed");
    expect(BREAKPOINT_REMOVED_NOTE).toContain("captured context");
    expect(BREAKPOINT_REMOVED_NOTE).toContain("transcript");
    expect(BREAKPOINT_REMOVED_NOTE).toContain("occurrence history");
    expect(BREAKPOINT_REMOVED_NOTE).toContain("read-only");
    expect(BREAKPOINT_REMOVED_NOTE).toContain("cannot be undone");
  });

  it("disables a mutating control for the pointer and for assistive tech alike", () => {
    expect(readOnlyControlProps()).toEqual({
      disabled: true,
      "aria-disabled": true,
      "data-tip": READ_ONLY_TIP,
    });
    expect(READ_ONLY_TIP).toContain("read-only");
  });
});

describe("the confirmation's no-undo promise (CON-011)", () => {
  it("says the removal cannot be undone and that nothing restores it", () => {
    const breakpoint: BreakpointSummary = {
      id: "BP-7",
      title: "Checkout total is wrong",
      lifecycleState: "active",
    };

    const body = removeConfirmation(breakpoint).body;

    expect(body).toContain("cannot be undone");
    expect(body).toMatch(/no way to restore/i);
  });
});
