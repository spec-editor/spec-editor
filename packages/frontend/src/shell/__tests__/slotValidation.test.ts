// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  getRecordedRegistrations,
  noteRegistration,
  resetSlotValidation,
  setRegisteringPlugin,
  validateRegistrations,
  type ValidationInput,
} from "../slotValidation";

// Pure-logic tests: no DOM, no React. `validateRegistrations` takes the
// registry's final state as input rather than reading it, so the two can be
// exercised — and reasoned about — separately. The one test that goes
// through the real `registry.ts` lives at the bottom.

beforeEach(() => {
  resetSlotValidation();
});

function check(overrides: Partial<ValidationInput> = {}) {
  return validateRegistrations({
    knownViewIds: [],
    registeredSectionIds: [],
    manifests: [],
    ...overrides,
  });
}

describe("view tools aimed at a view that does not exist", () => {
  it("is reported, with the plugin and the known ids", () => {
    setRegisteringPlugin("reviews");
    noteRegistration("viewTools", "pipelin"); // typo for "pipeline"

    const problems = check({ knownViewIds: ["diagram", "pipeline"] });

    expect(problems).toHaveLength(1);
    expect(problems[0].plugin).toBe("reviews");
    expect(problems[0].message).toContain('"pipelin"');
    expect(problems[0].message).toContain("diagram, pipeline");
  });

  it("is not reported when the view exists", () => {
    setRegisteringPlugin("reviews");
    noteRegistration("viewTools", "pipeline");

    expect(check({ knownViewIds: ["pipeline"] })).toEqual([]);
  });

  it("does not care in which order the two were registered", () => {
    // The reason validation is deferred at all: a bundle may register tools
    // for a view that another bundle — or its own next line — declares.
    setRegisteringPlugin("reviews");
    noteRegistration("viewTools", "pipeline");
    noteRegistration("section", "ops");

    expect(check({ knownViewIds: ["pipeline"], registeredSectionIds: ["ops"] })).toEqual([]);
  });

  it("reports one typo once, however many times it was registered", () => {
    // `next dev` re-runs a bundle's `register(shell)` on hot reload — which
    // is why the registry is idempotent in the first place. One mistake
    // must not turn into a growing pile of identical notices.
    setRegisteringPlugin("reviews");
    noteRegistration("viewTools", "pipelin");
    noteRegistration("viewTools", "pipelin");
    noteRegistration("viewTools", "pipelin");

    expect(check({ knownViewIds: ["pipeline"] })).toHaveLength(1);
  });

  it("still reports the same unknown view claimed by two plugins", () => {
    setRegisteringPlugin("reviews");
    noteRegistration("viewTools", "ghost");
    setRegisteringPlugin("other");
    noteRegistration("viewTools", "ghost");

    const problems = check({ knownViewIds: [] });
    expect(problems).toHaveLength(2);
    expect(problems.map((p) => p.plugin)).toEqual(["reviews", "other"]);
  });

  it("names the shell when the shell itself registered it", () => {
    setRegisteringPlugin(null);
    noteRegistration("viewTools", "ghost");

    const problems = check({ knownViewIds: [] });
    expect(problems[0].plugin).toBeNull();
    expect(problems[0].message).toContain("the shell");
    expect(problems[0].message).toContain("(none registered)");
  });
});

describe("view ids must be unique", () => {
  it("reports an id claimed twice", () => {
    const problems = check({ knownViewIds: ["diagram", "pipeline", "diagram"] });

    expect(problems).toHaveLength(1);
    expect(problems[0].message).toContain('"diagram"');
    expect(problems[0].message).toContain("unique");
  });

  it("says nothing when every id is distinct", () => {
    expect(check({ knownViewIds: ["diagram", "pipeline"] })).toEqual([]);
  });
});

describe("manifest and registrations must agree", () => {
  it("reports a section declared but never registered", () => {
    const problems = check({
      registeredSectionIds: [],
      manifests: [{ name: "reviews", sections: [{ id: "ops" }] }],
    });

    expect(problems).toHaveLength(1);
    expect(problems[0].plugin).toBe("reviews");
    expect(problems[0].message).toContain("never registered it");
  });

  it("reports a section registered but not declared", () => {
    setRegisteringPlugin("reviews");
    noteRegistration("section", "ops");

    const problems = check({
      registeredSectionIds: ["ops"],
      manifests: [{ name: "reviews", sections: [] }],
    });

    expect(problems).toHaveLength(1);
    expect(problems[0].message).toContain("does not declare");
  });

  it("says nothing when they match", () => {
    setRegisteringPlugin("reviews");
    noteRegistration("section", "ops");

    expect(
      check({
        registeredSectionIds: ["ops"],
        manifests: [{ name: "reviews", sections: [{ id: "ops" }] }],
      }),
    ).toEqual([]);
  });

  it("tolerates a section registered twice by the same plugin", () => {
    // `registerSection` is idempotent by id — a bundle re-registering after
    // a hot reload replaces in place, and must not be reported for it.
    setRegisteringPlugin("reviews");
    noteRegistration("section", "ops");
    noteRegistration("section", "ops");

    expect(
      check({
        registeredSectionIds: ["ops"],
        manifests: [{ name: "reviews", sections: [{ id: "ops" }] }],
      }),
    ).toEqual([]);
  });

  it("ignores a manifest with no sections at all", () => {
    expect(check({ manifests: [{ name: "reviews" }] })).toEqual([]);
  });
});

describe("two claimants for one keyed slot", () => {
  it("reports a detail section id registered twice", () => {
    setRegisteringPlugin("reviews");
    noteRegistration("detailSection", "coverage");
    setRegisteringPlugin("other");
    noteRegistration("detailSection", "coverage");

    const problems = check();
    expect(problems).toHaveLength(1);
    expect(problems[0].message).toContain("Detail section");
    expect(problems[0].message).toContain('"coverage"');
    expect(problems[0].message).toContain("Only one of them renders");
  });

  it("reports a diagram overlay id registered twice", () => {
    setRegisteringPlugin("reviews");
    noteRegistration("diagramOverlay", "trace");
    setRegisteringPlugin(null);
    noteRegistration("diagramOverlay", "trace");

    const problems = check();
    expect(problems).toHaveLength(1);
    expect(problems[0].message).toContain("Diagram overlay");
  });

  it("says nothing for distinct ids", () => {
    setRegisteringPlugin("reviews");
    noteRegistration("detailSection", "coverage");
    noteRegistration("detailSection", "risk");

    expect(check()).toEqual([]);
  });

  it("says nothing when ONE plugin registers the same id twice", () => {
    // The idempotent case the registry is built for: a hot reload in
    // `next dev` re-runs `register(shell)`, and the second call replaces
    // the first rather than competing with it. Only distinct claimants are
    // a defect — this is the difference between a real shadowing bug and a
    // notice that appears every time someone saves a file.
    setRegisteringPlugin("reviews");
    noteRegistration("detailSection", "coverage");
    noteRegistration("detailSection", "coverage");
    noteRegistration("diagramOverlay", "trace");
    noteRegistration("diagramOverlay", "trace");

    expect(check()).toEqual([]);
  });
});

describe("a clean load", () => {
  it("produces no problems at all", () => {
    setRegisteringPlugin("reviews");
    noteRegistration("section", "ops");
    noteRegistration("viewTools", "pipeline");
    noteRegistration("detailSection", "coverage");
    noteRegistration("diagramOverlay", "trace");

    expect(
      check({
        knownViewIds: ["diagram", "pipeline"],
        registeredSectionIds: ["spec", "ops"],
        manifests: [{ name: "reviews", sections: [{ id: "ops" }] }],
      }),
    ).toEqual([]);
  });
});

describe("recording", () => {
  it("attributes registrations to whoever was registering", () => {
    setRegisteringPlugin("reviews");
    noteRegistration("section", "ops");
    setRegisteringPlugin(null);
    noteRegistration("section", "spec");

    expect(getRecordedRegistrations()).toEqual([
      { kind: "section", target: "ops", plugin: "reviews" },
      { kind: "section", target: "spec", plugin: null },
    ]);
  });

  it("is cleared by reset", () => {
    noteRegistration("section", "ops");
    resetSlotValidation();
    expect(getRecordedRegistrations()).toEqual([]);
  });
});

describe("the real registry records through to validation", () => {
  it("catches a typo passed to registerViewTools", async () => {
    const { registerViewTools } = await import("../registry");

    resetSlotValidation();
    setRegisteringPlugin("reviews");
    registerViewTools("no-such-view", () => null);
    setRegisteringPlugin(null);

    const problems = check({ knownViewIds: ["diagram"] });
    expect(problems).toHaveLength(1);
    expect(problems[0].message).toContain('"no-such-view"');
  });
});

// ── Through the real loader ──

describe("loadPlugins runs the check and reports through pluginsState", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    delete (window as { __SPEC_EDITOR_PLUGIN_MANIFESTS__?: string[] }).__SPEC_EDITOR_PLUGIN_MANIFESTS__;
  });

  it("finds nothing to report when no plugin loads at all", async () => {
    // The OSS shape: `SPEC_EDITOR_PROFILE=oss`, no plugin reported by
    // `/capabilities`, so the shell registers its own Spec section and
    // nothing else. This must stay silent — a boundary check that
    // complains when the boundary is being respected is worse than none.
    const { loadPlugins, pluginsState } = await import("../pluginLoader");

    resetSlotValidation();
    window.__SPEC_EDITOR_PLUGIN_MANIFESTS__ = [];

    const results = await loadPlugins({} as never);

    expect(results).toEqual([]);
    expect(pluginsState.slotProblems).toEqual([]);
  });

  it("surfaces a plugin's unknown view id on pluginsState", async () => {
    const { loadPlugins, pluginsState } = await import("../pluginLoader");

    const entry =
      "data:text/javascript," +
      encodeURIComponent(
        'export default function register(shell){ shell.api.registerViewTools("no-such-view-at-all", () => null); }',
      );
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        ({
          ok: true,
          status: 200,
          json: async () => ({
            name: "typo-plugin",
            version: "0.0.1",
            entry,
            sections: [],
          }),
        }) as Response,
      ),
    );
    window.__SPEC_EDITOR_PLUGIN_MANIFESTS__ = ["http://127.0.0.1:9999/manifest.json"];

    resetSlotValidation();
    const { registerViewTools } = await import("../registry");
    await loadPlugins({ api: { registerViewTools } } as never);

    const reported = pluginsState.slotProblems.filter((p) =>
      p.message.includes("no-such-view-at-all"),
    );
    expect(reported).toHaveLength(1);
    expect(reported[0].plugin).toBe("typo-plugin");
  });
});
