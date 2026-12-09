// @vitest-environment jsdom
/**
 * @implements WID-046
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { createDefaultInboxFilterState, type InboxFilterState } from "../inboxFilters";
import {
  parseInboxFilterStateFromSearch,
  readInboxFilterStateFromUrl,
  serializeInboxFilterState,
  useInboxFilterUrlState,
  writeInboxFilterStateToUrl,
} from "../inboxFilterUrl";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("parseInboxFilterStateFromSearch", () => {
  it("falls back to the default state when the search string is empty", () => {
    expect(parseInboxFilterStateFromSearch("")).toEqual(createDefaultInboxFilterState());
  });

  it("falls back to the default state when both params are absent", () => {
    expect(parseInboxFilterStateFromSearch("?other=1")).toEqual(createDefaultInboxFilterState());
  });

  it("parses valid kinds and sources", () => {
    expect(parseInboxFilterStateFromSearch("?inboxKinds=question,gate&inboxSources=run,agent")).toEqual({
      kinds: ["question", "gate"],
      sources: ["run", "agent"],
      query: "", handled: false, team: false,
    });
  });

  it("treats an explicit empty sources param as no restriction", () => {
    expect(parseInboxFilterStateFromSearch("?inboxKinds=question&inboxSources=")).toEqual({
      kinds: ["question"],
      sources: [],
      query: "", handled: false, team: false,
    });
  });

  it("falls back to the default kinds when the param holds an unknown value, without resetting sources", () => {
    expect(parseInboxFilterStateFromSearch("?inboxKinds=question,bogus&inboxSources=run")).toEqual({
      kinds: createDefaultInboxFilterState().kinds,
      sources: ["run"],
      query: createDefaultInboxFilterState().query, handled: false, team: false,
    });
  });

  it("falls back to the default sources when the param holds an unknown value, without resetting kinds", () => {
    expect(parseInboxFilterStateFromSearch("?inboxKinds=question&inboxSources=bogus")).toEqual({
      kinds: ["question"],
      sources: createDefaultInboxFilterState().sources,
      query: createDefaultInboxFilterState().query, handled: false, team: false,
    });
  });

  it("falls back to the default kinds when the param is empty", () => {
    expect(parseInboxFilterStateFromSearch("?inboxKinds=&inboxSources=run")).toEqual({
      kinds: createDefaultInboxFilterState().kinds,
      sources: ["run"],
      query: createDefaultInboxFilterState().query, handled: false, team: false,
    });
  });
});

describe("serializeInboxFilterState", () => {
  it("round-trips through parseInboxFilterStateFromSearch", () => {
    const state: InboxFilterState = { kinds: ["question", "failed"], sources: ["delivery-element"], query: "", handled: false, team: false };
    expect(parseInboxFilterStateFromSearch(serializeInboxFilterState(state))).toEqual(state);
  });

  it("round-trips an empty sources selection", () => {
    const state: InboxFilterState = { kinds: ["gate"], sources: [], query: "", handled: false, team: false };
    expect(parseInboxFilterStateFromSearch(serializeInboxFilterState(state))).toEqual(state);
  });

  it("preserves unrelated params already on the search string", () => {
    const state: InboxFilterState = { kinds: ["question"], sources: [], query: "", handled: false, team: false };
    const result = serializeInboxFilterState(state, "?view=inbox&element=q-1");
    const params = new URLSearchParams(result);
    expect(params.get("view")).toBe("inbox");
    expect(params.get("element")).toBe("q-1");
    expect(params.get("inboxKinds")).toBe("question");
  });
});

describe("readInboxFilterStateFromUrl / writeInboxFilterStateToUrl", () => {
  beforeEach(() => {
    window.history.replaceState(null, "", "/");
  });

  it("reads the default state when the URL has no filter params", () => {
    expect(readInboxFilterStateFromUrl(window)).toEqual(createDefaultInboxFilterState());
  });

  it("writes the state to the URL with replaceState, and reads it back", () => {
    const state: InboxFilterState = { kinds: ["blocked", "failed"], sources: ["agent"], query: "", handled: false, team: false };
    writeInboxFilterStateToUrl(state, window);
    expect(window.location.search).toContain("inboxKinds=blocked%2Cfailed");
    expect(readInboxFilterStateFromUrl(window)).toEqual(state);
  });

  it("does not push a new history entry", () => {
    const before = window.history.length;
    writeInboxFilterStateToUrl({ kinds: ["question"], sources: [], query: "", handled: false, team: false }, window);
    expect(window.history.length).toBe(before);
  });
});

describe("useInboxFilterUrlState", () => {
  let container: HTMLDivElement;
  let root: Root;
  let latest: [InboxFilterState, (next: InboxFilterState) => void] | null = null;

  function Host() {
    latest = useInboxFilterUrlState(window);
    return null;
  }

  beforeEach(() => {
    window.history.replaceState(null, "", "/");
    container = document.createElement("div");
    document.body.appendChild(container);
    act(() => {
      root = createRoot(container);
    });
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
    latest = null;
  });

  it("hydrates from the URL on mount", () => {
    window.history.replaceState(null, "", "/?inboxKinds=gate&inboxSources=run");
    act(() => {
      root.render(<Host />);
    });
    expect(latest?.[0]).toEqual({ kinds: ["gate"], sources: ["run"], query: "", handled: false, team: false });
  });

  it("falls back to the default state when the URL has no filter params", () => {
    act(() => {
      root.render(<Host />);
    });
    expect(latest?.[0]).toEqual(createDefaultInboxFilterState());
  });

  it("writes to the URL when the filter state changes", () => {
    act(() => {
      root.render(<Host />);
    });
    const setFilters = latest![1];
    act(() => {
      setFilters({ kinds: ["failed"], sources: ["delivery-element"], query: "", handled: false, team: false });
    });
    expect(latest?.[0]).toEqual({ kinds: ["failed"], sources: ["delivery-element"], query: "", handled: false, team: false });
    expect(window.location.search).toContain("inboxKinds=failed");
    expect(window.location.search).toContain("inboxSources=delivery-element");
  });
});

describe("SRC-BUG-801 handled-by-agents filter", () => {
  it("hides handled rows by default and shows them behind the control", async () => {
    const { filterInboxRows, createDefaultInboxFilterState: mk } = await import("../inboxFilters");
    const rows = [
      { id: "Q-1", kind: "question" as const },
      { id: "Q-2", kind: "question" as const, handled: true },
    ];
    expect(filterInboxRows(rows, mk()).rows.map((r) => r.id)).toEqual(["Q-1"]);
    expect(filterInboxRows(rows, { ...mk(), handled: true }).rows).toHaveLength(2);
  });

  it("round-trips through the URL", () => {
    const state = { ...createDefaultInboxFilterState(), handled: true };
    expect(parseInboxFilterStateFromSearch(serializeInboxFilterState(state)).handled).toBe(true);
  });
});
