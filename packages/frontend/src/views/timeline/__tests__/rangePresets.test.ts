import { describe, expect, it } from "vitest";
import { RANGE_PRESETS, domainForPreset, matchesPreset } from "../rangePresets";

const DAY_MS = 24 * 60 * 60 * 1000;
const fullStart = 0;
const fullEnd = 100 * DAY_MS;

describe("domainForPreset", () => {
  it("anchors a time-window preset to fullEnd", () => {
    const preset = RANGE_PRESETS.find((p) => p.key === "24h")!;
    expect(domainForPreset(preset, fullStart, fullEnd)).toEqual({
      domainStart: fullEnd - DAY_MS,
      domainEnd: fullEnd,
    });
  });

  it("clamps a time-window preset to fullStart when the span exceeds the data range", () => {
    const preset = RANGE_PRESETS.find((p) => p.key === "30d")!;
    const shortFullEnd = 10 * DAY_MS;
    expect(domainForPreset(preset, fullStart, shortFullEnd)).toEqual({
      domainStart: fullStart,
      domainEnd: shortFullEnd,
    });
  });

  it("fits the whole range for the All preset", () => {
    const preset = RANGE_PRESETS.find((p) => p.key === "all")!;
    expect(domainForPreset(preset, fullStart, fullEnd)).toEqual({
      domainStart: fullStart,
      domainEnd: fullEnd,
    });
  });
});

describe("matchesPreset", () => {
  const preset7d = RANGE_PRESETS.find((p) => p.key === "7d")!;

  it("matches when the domain exactly equals the preset's domain", () => {
    const domain = domainForPreset(preset7d, fullStart, fullEnd);
    expect(matchesPreset(domain, preset7d, fullStart, fullEnd)).toBe(true);
  });

  it("tolerates tiny floating-point drift", () => {
    const domain = domainForPreset(preset7d, fullStart, fullEnd);
    expect(
      matchesPreset(
        { domainStart: domain.domainStart + 0.4, domainEnd: domain.domainEnd - 0.4 },
        preset7d,
        fullStart,
        fullEnd,
      ),
    ).toBe(true);
  });

  it("stops matching once the user zooms/pans/brushes away from the preset", () => {
    const domain = domainForPreset(preset7d, fullStart, fullEnd);
    const zoomed = { domainStart: domain.domainStart + DAY_MS, domainEnd: domain.domainEnd };
    expect(matchesPreset(zoomed, preset7d, fullStart, fullEnd)).toBe(false);
  });

  it("only one preset matches a given domain", () => {
    const domain = domainForPreset(preset7d, fullStart, fullEnd);
    const matches = RANGE_PRESETS.filter((p) => matchesPreset(domain, p, fullStart, fullEnd));
    expect(matches.map((p) => p.key)).toEqual(["7d"]);
  });
});
