// @vitest-environment jsdom
/**
 * @implements WID-061
 * @implements WID-063
 */
import { beforeEach, describe, expect, it } from "vitest";
import {
  parseTreeFilterStateFromSearch,
  readTreeFilterStateFromUrl,
  serializeTreeFilterState,
  writeTreeFilterStateToUrl,
  type TreeFilterUrlState,
} from "../treeFilterUrl";

const DEFAULTS: TreeFilterUrlState = {
  unlinkedOnly: false,
  filter: "",
  aspect: null,
  status: null,
  showArchive: false,
};

describe("parseTreeFilterStateFromSearch", () => {
  it("falls back to the default state when the search string is empty", () => {
    expect(parseTreeFilterStateFromSearch("")).toEqual(DEFAULTS);
  });

  it("falls back to the default state when no filter params are present", () => {
    expect(parseTreeFilterStateFromSearch("?view=diagram")).toEqual(DEFAULTS);
  });

  it("parses unlinked, filter and onlyAspect together", () => {
    expect(parseTreeFilterStateFromSearch("?unlinked=1&filter=login&onlyAspect=modules")).toEqual({
      unlinkedOnly: true,
      filter: "login",
      aspect: "modules",
      status: null,
      showArchive: false,
    });
  });

  it("treats any unlinked value other than '1' as off", () => {
    expect(parseTreeFilterStateFromSearch("?unlinked=true")).toEqual(DEFAULTS);
  });

  it("ignores a legacy ?suspect=1 param (WID-063: no suspect filter)", () => {
    expect(parseTreeFilterStateFromSearch("?suspect=1")).toEqual(DEFAULTS);
  });
});

describe("serializeTreeFilterState", () => {
  it("round-trips through parseTreeFilterStateFromSearch", () => {
    const state: TreeFilterUrlState = {
      unlinkedOnly: true,
      filter: "login",
      aspect: "modules",
      status: "confirmed",
      showArchive: false,
    };
    expect(parseTreeFilterStateFromSearch(serializeTreeFilterState(state))).toEqual(state);
  });

  it("omits off-default fields instead of writing empty/zero params", () => {
    const result = serializeTreeFilterState(DEFAULTS);
    expect(result).toBe("");
  });

  it("preserves unrelated params already on the search string", () => {
    const result = serializeTreeFilterState(
      { unlinkedOnly: true, filter: "", aspect: null, status: null },
      "?view=diagram&element=SRC-1",
    );
    const params = new URLSearchParams(result);
    expect(params.get("view")).toBe("diagram");
    expect(params.get("element")).toBe("SRC-1");
    expect(params.get("unlinked")).toBe("1");
  });

  it("clears a previously-set param once its field goes back to the default", () => {
    const result = serializeTreeFilterState(DEFAULTS, "?unlinked=1&filter=login&onlyAspect=modules");
    expect(result).toBe("");
  });
});

describe("readTreeFilterStateFromUrl / writeTreeFilterStateToUrl", () => {
  beforeEach(() => {
    window.history.replaceState(null, "", "/");
  });

  it("reads the default state when the URL has no filter params", () => {
    expect(readTreeFilterStateFromUrl(window)).toEqual(DEFAULTS);
  });

  it("writes the state to the URL with replaceState, and reads it back", () => {
    const state: TreeFilterUrlState = {
      unlinkedOnly: true,
      filter: "orphan",
      aspect: "source",
      status: "confirmed",
      showArchive: false,
    };
    writeTreeFilterStateToUrl(state, window);
    expect(window.location.search).toContain("unlinked=1");
    expect(readTreeFilterStateFromUrl(window)).toEqual(state);
  });

  it("does not push a new history entry", () => {
    const before = window.history.length;
    writeTreeFilterStateToUrl(
      { unlinkedOnly: true, filter: "", aspect: null, status: null },
      window,
    );
    expect(window.history.length).toBe(before);
  });
});
