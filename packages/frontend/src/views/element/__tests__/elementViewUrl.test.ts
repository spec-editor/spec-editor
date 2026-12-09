// @vitest-environment jsdom
/**
 * @implements COM-510
 */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { getRegisteredSections, registerSection } from "@/shell/registry";
import {
  DEFAULT_OBSERVATION_WINDOW,
  parseElementViewParams,
  viewStateFromUrl,
  resolveViewFromAxisParams,
  serializeElementViewParams,
  viewStateToUrl,
} from "../elementViewUrl";

afterEach(() => {
  for (const section of getRegisteredSections()) {
    if (section.id === "delivery-run-text-test" || section.id === "inbox") {
      registerSection({ ...section, views: [] });
    }
  }
});

describe("parseElementViewParams", () => {
  it("parses element/time/media/window all together", () => {
    expect(parseElementViewParams("?element=IMP-1&time=run&media=text&window=7d")).toEqual({
      elementId: "IMP-1",
      timeAxis: "run",
      mediaAxis: "text",
      window: "7d",
    });
  });

  it("falls back window to the default when absent", () => {
    expect(parseElementViewParams("?element=IMP-1")).toEqual({
      elementId: "IMP-1",
      timeAxis: null,
      mediaAxis: null,
      window: DEFAULT_OBSERVATION_WINDOW,
    });
  });

  it("treats an unrecognized time/media value as absent (null), not a crash", () => {
    expect(parseElementViewParams("?time=bogus&media=bogus")).toEqual({
      elementId: null,
      timeAxis: null,
      mediaAxis: null,
      window: DEFAULT_OBSERVATION_WINDOW,
    });
  });

  it("no params at all → every field null/default", () => {
    expect(parseElementViewParams("")).toEqual({
      elementId: null,
      timeAxis: null,
      mediaAxis: null,
      window: DEFAULT_OBSERVATION_WINDOW,
    });
  });
});

describe("resolveViewFromAxisParams", () => {
  it("returns null when neither time nor media is present", () => {
    expect(
      resolveViewFromAxisParams(
        { elementId: null, timeAxis: null, mediaAxis: null, window: DEFAULT_OBSERVATION_WINDOW },
        "diagram",
      ),
    ).toBeNull();
  });

  it("resolves Run × Text to the axis-eligible log, never the Inbox", () => {
    const Stub = () => null;
    registerSection({
      id: "delivery-run-text-test",
      label: "Delivery",
      order: 998,
      views: [{ id: "run-log-test", label: "Log", tip: "", component: Stub, timeAxis: "run", mediaAxis: "text" }],
    } as never);
    registerSection({
      id: "inbox",
      label: "Inbox",
      order: 999,
      views: [{ id: "inbox", label: "Inbox", tip: "", component: Stub, timeAxis: "run", mediaAxis: "text" }],
    } as never);
    expect(resolveViewFromAxisParams(parseElementViewParams("?time=run&media=text"), "diagram")).toBe("run-log-test");
    expect(resolveViewFromAxisParams(parseElementViewParams("?time=run&media=text"), "inbox")).toBe("run-log-test");
  });
});

describe("serializeElementViewParams / parseElementViewParams round-trip", () => {
  it("round-trips the element and window through a diagram (design/text) view", () => {
    const search = serializeElementViewParams({ elementId: "IMP-1", viewMode: "diagram", window: "7d" });
    const parsed = parseElementViewParams(search);
    expect(parsed.elementId).toBe("IMP-1");
    expect(parsed.window).toBe("7d");
    expect(parsed.timeAxis).toBe("design");
    expect(parsed.mediaAxis).toBe("text");
  });

  it("preserves unrelated params already on the search string", () => {
    const search = serializeElementViewParams(
      { elementId: "IMP-1", viewMode: "diagram", window: "7d" },
      "?view=diagram&foo=bar",
    );
    const params = new URLSearchParams(search);
    expect(params.get("foo")).toBe("bar");
    expect(params.get("view")).toBe("diagram");
  });

  it("clears the element param when null", () => {
    const search = serializeElementViewParams({ elementId: null, viewMode: "diagram", window: "24h" });
    expect(new URLSearchParams(search).has("element")).toBe(false);
  });
});

describe("viewStateFromUrl / viewStateToUrl", () => {
  beforeEach(() => {
    window.history.replaceState(null, "", "/");
  });

  it("writes element/time/media/window onto the URL and reads them back", () => {
    viewStateToUrl({ elementId: "IMP-1", viewMode: "diagram", window: "7d" }, window);
    expect(window.location.search).toContain("element=IMP-1");
    expect(window.location.search).toContain("time=design");
    expect(window.location.search).toContain("media=text");
    expect(window.location.search).toContain("window=7d");
    expect(viewStateFromUrl(window)).toEqual({
      elementId: "IMP-1",
      timeAxis: "design",
      mediaAxis: "text",
      window: "7d",
    });
  });

  it("opening a copied link reproduces the same view (round trip via replaceState)", () => {
    viewStateToUrl({ elementId: "IMP-1", viewMode: "diagram", window: "24h" }, window);
    const search = window.location.search;
    window.history.replaceState(null, "", "/");
    window.history.replaceState(null, "", `/${search}`);
    const parsed = viewStateFromUrl(window);
    expect(parsed.elementId).toBe("IMP-1");
    expect(parsed.window).toBe("24h");
  });
});

describe("element history", () => {
  beforeEach(() => {
    window.history.replaceState(null, "", "/");
    vi.restoreAllMocks();
  });

  it("element history refinement replaces; element change pushes", () => {
    viewStateToUrl({ elementId: "IMP-1", viewMode: "diagram", window: "24h" }, window);
    const push = vi.spyOn(window.history, "pushState");
    const replace = vi.spyOn(window.history, "replaceState");

    viewStateToUrl({ elementId: "IMP-2", viewMode: "diagram", window: "24h" }, window);
    expect(push).toHaveBeenCalledTimes(1);
    expect(replace).not.toHaveBeenCalled();

    viewStateToUrl({ elementId: "IMP-2", viewMode: "diagram", window: "7d" }, window);
    viewStateToUrl(
      { elementId: "IMP-2", viewMode: "diagram", window: "7d", axis: { timeAxis: "run", mediaAxis: "text" } },
      window,
    );
    expect(push).toHaveBeenCalledTimes(1);
    expect(replace).toHaveBeenCalledTimes(2);
  });
});

describe("lossless round-trip over every time x media axis combination", () => {
  const Stub = () => null;
  const combos = (["design", "run"] as const).flatMap((time) =>
    (["text", "image", "dynamic"] as const).map((media) => ({ time, media })),
  );

  beforeAll(() => {
    registerSection({
      id: "axes-test",
      label: "axes",
      order: 999,
      views: combos.map(({ time, media }) => ({
        id: `v-${time}-${media}`,
        label: `${time}/${media}`,
        tip: "",
        component: Stub,
        timeAxis: time,
        mediaAxis: media,
      })),
    } as never);
  });

  for (const { time, media } of combos) {
    it(`element + time=${time} + media=${media} + window survive serialize -> parse -> resolve`, () => {
      const viewMode = `v-${time}-${media}`;
      const parsed = parseElementViewParams(
        serializeElementViewParams({ elementId: "REQ-063", viewMode, window: "7d" }),
      );
      expect(parsed).toEqual({ elementId: "REQ-063", timeAxis: time, mediaAxis: media, window: "7d" });
      expect(resolveViewFromAxisParams(parsed, "v-design-text")).toBe(viewMode);
    });
  }
});
