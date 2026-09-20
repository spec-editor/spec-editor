import { describe, expect, it } from "vitest";
import { formatMetrics, isMetricsEmpty, type MetricsResult } from "../metrics";

const REAL: MetricsResult = {
  total_elements: 315,
  coverage_ratio: 0.9111,
  orphan_elements: 0,
  cross_aspect_relationships: 2440,
  aspects: {
    user_scenarios: 105,
    metrics: 16,
    non_functional: 6,
    user_interface: 20,
    implementation: 65,
    sources: 40,
    modules: 38,
    data_entities: 25,
  },
};

const EMPTY_RACE: MetricsResult = {
  total_elements: 0,
  coverage_ratio: 0,
  orphan_elements: 0,
  cross_aspect_relationships: 0,
  aspects: {},
};

describe("isMetricsEmpty", () => {
  it("is true for null/undefined", () => {
    expect(isMetricsEmpty(null)).toBe(true);
    expect(isMetricsEmpty(undefined)).toBe(true);
  });

  it("is true for the all-zero/empty-aspects shape (racy run_metrics)", () => {
    expect(isMetricsEmpty(EMPTY_RACE)).toBe(true);
  });

  it("is false when there is real data", () => {
    expect(isMetricsEmpty(REAL)).toBe(false);
  });

  it("is false for a genuinely tiny but non-empty project", () => {
    expect(
      isMetricsEmpty({
        total_elements: 1,
        coverage_ratio: 0,
        orphan_elements: 1,
        cross_aspect_relationships: 0,
        aspects: { modules: 1 },
      }),
    ).toBe(false);
  });
});

describe("formatMetrics", () => {
  it("shows placeholders for null", () => {
    const fm = formatMetrics(null);
    expect(fm.loaded).toBe(false);
    expect(fm.elements).toBe("—");
    expect(fm.aspects).toBe("—");
    expect(fm.coverage).toBe("—");
    expect(fm.orphans).toBe("—");
    expect(fm.crossLinks).toBe("—");
  });

  it("shows placeholders for the racy all-zero shape instead of 0s", () => {
    const fm = formatMetrics(EMPTY_RACE);
    expect(fm.loaded).toBe(false);
    expect(fm.elements).toBe("—");
    expect(fm.coverage).toBe("—");
  });

  it("formats real metrics", () => {
    const fm = formatMetrics(REAL);
    expect(fm.loaded).toBe(true);
    expect(fm.elements).toBe("315");
    expect(fm.aspects).toBe("8");
    expect(fm.coverage).toBe("91%");
    expect(fm.orphans).toBe("0");
    expect(fm.crossLinks).toBe("2440");
    expect(fm.coveragePct).toBe(91);
    expect(fm.orphanCount).toBe(0);
  });
});
