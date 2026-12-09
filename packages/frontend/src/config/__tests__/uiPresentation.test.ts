/**
 * @implements REQ-055
 * @implements REQ-056
 * @implements CON-020
 * @implements WID-077
 *
 * The presentation config is the single declarative source the views read:
 * one interface language, a finite loading limit, legend definitions for the
 * three graphical views, and the Trace map's start budget.
 */
import { describe, expect, it } from "vitest";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  INTERFACE_LANGUAGE,
  LOADING_TIMEOUT_MS,
  TRACE_MAP_BUDGET,
  legendEntries,
  legendKeys,
  uiText,
} from "../uiPresentation";
import { ASPECT_LABELS, colors } from "@/styles/theme";
import config from "../ui-presentation.json";

/** Every file under `dir`, walked in-process: the HOST-sn1 runner has no rg. */
function* filesUnder(dir: string): Generator<string> {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) yield* filesUnder(path);
    else if (entry.isFile()) yield path;
  }
}

/** @implements WID-086 */
it("aspect label user interface uses the display name without a legacy alias", () => {
  expect(ASPECT_LABELS.user_interface).toBe("🖥️ User Interface");
  expect(config.strings.aspect_user_interface).toBe("🖥️ User Interface");
  // Keep the retired spellings out of src, including this regression test.
  const retiredAlias = ["ui", "states"].join("_");
  const retiredLabel = ["UI", "States"].join(" ");
  expect(ASPECT_LABELS).not.toHaveProperty(retiredAlias);
  expect(config.strings).not.toHaveProperty(`aspect_${retiredAlias}`);
  expect(JSON.stringify(ASPECT_LABELS)).not.toContain(retiredLabel);
  expect(JSON.stringify(config)).not.toContain(retiredLabel);
  const src = fileURLToPath(new URL("../..", import.meta.url));
  const hits = [...filesUnder(src)].filter((file) => {
    const text = readFileSync(file, "utf8");
    return text.includes(retiredAlias) || text.includes(retiredLabel);
  });
  expect(hits).toEqual([]);
});

describe("interface language (REQ-055)", () => {
  it("declares exactly one interface language", () => {
    expect(INTERFACE_LANGUAGE).toBe("en");
  });

  it("serves labels from the config and substitutes placeholders", () => {
    expect(uiText("retry")).toBe("Retry");
    expect(uiText("traceMapCounter", { shown: 40, total: 820 })).toBe(
      "Showing 40 of 820 nodes",
    );
  });

  it("returns the key itself for a label that is not in the config", () => {
    expect(uiText("noSuchLabel")).toBe("noSuchLabel");
  });

  // @implements CON-214
  // @implements REQ-072
  it("defines English presentation catalog labels for element card live signals and state coverage", () => {
    const keys = [
      "cardLiveSignals",
      "cardEmptyLiveSignals",
      "cardLiveDeclaredSignal",
      "cardLiveObserved",
      "cardLiveNotObserved",
      "cardLiveWaiting",
      "cardLiveOverdue",
      "cardLiveExpectedAt",
      "cardLiveLastObservation",
      "cardLiveRevision",
      "cardLiveEventLink",
      "cardLiveStateCoverage",
      "cardLiveState_ok",
      "cardLiveState_empty",
      "cardLiveState_refused",
      "cardLiveStateStatus",
    ] as const;
    for (const key of keys) {
      const value = config.strings[key];
      expect(typeof value, key).toBe("string");
      expect(value.length, key).toBeGreaterThan(0);
      expect(value, key).not.toMatch(/[\u0400-\u04FF]/);
    }
    expect(uiText("cardLiveRevision", { revision: "rev-42" })).toBe("revision rev-42");
    expect(uiText("cardLiveEventLink", { seq: 17 })).toBe("event #17");
    expect(uiText("cardLiveStateStatus", { state: uiText("cardLiveState_ok"), status: uiText("cardLiveObserved") })).toBe(
      "ok: observed",
    );
    expect(uiText("cardLiveStateStatus", { state: uiText("cardLiveState_refused"), status: uiText("cardLiveNotObserved") })).toBe(
      "refused: not observed",
    );
  });
});

describe("loading limit (CON-020)", () => {
  it("defaults to 10 seconds", () => {
    expect(LOADING_TIMEOUT_MS).toBe(10_000);
  });
});

describe("legends (REQ-056)", () => {
  it("lists only the notations present in the data set", () => {
    const entries = legendEntries("traceMap", ["health:hole", "edge:implements"]);
    expect(entries.map((e) => e.key)).toEqual(["health:hole", "edge:implements"]);
  });

  it("recomputes when the active key set changes", () => {
    const before = legendEntries("traceMap", ["health:ok", "health:bug"]);
    const after = legendEntries("traceMap", ["health:ok"]);
    expect(before).toHaveLength(2);
    expect(after.map((e) => e.key)).toEqual(["health:ok"]);
  });

  it("resolves a colour token against the theme instead of duplicating hexes", () => {
    const [entry] = legendEntries("traceMap", ["health:violated"]);
    expect(entry.color).toBe(colors.accent.error);
  });

  it("defines a legend for each of the three graphical views", () => {
    for (const view of ["traceMap", "timeline", "orgGraph"] as const) {
      expect(legendKeys(view).length).toBeGreaterThan(0);
    }
  });

  it("gives every entry a label in the interface language", () => {
    for (const view of ["traceMap", "timeline", "orgGraph"] as const) {
      const all = legendEntries(view, legendKeys(view));
      for (const entry of all) {
        expect(entry.label).toMatch(/[A-Za-z]/);
        expect(entry.color).toBeTruthy();
      }
    }
  });
});

describe("Trace map start budget (WID-077)", () => {
  it("bounds the opening node set and offers the three expansion steps", () => {
    expect(TRACE_MAP_BUDGET.neighbourhoodDepth).toBeGreaterThan(0);
    expect(TRACE_MAP_BUDGET.defaultSliceSize).toBeGreaterThan(0);
    expect(TRACE_MAP_BUDGET.minFitZoom).toBeGreaterThan(0);
    expect([...TRACE_MAP_BUDGET.expansionSteps]).toEqual(["neighbours", "aspect", "graph"]);
  });
});
