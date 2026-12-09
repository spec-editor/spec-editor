import { describe, expect, it } from "vitest";
import { standStaleness } from "../standStaleness";

const H = 3_600_000;

describe("standStaleness (REQ-045)", () => {
  it("reports the lag in hours and since when deploy is broken", () => {
    expect(standStaleness({ lastDeployAt: 0, lastClosureAt: 8 * H, brokenSince: 2 * H })).toEqual({
      lagHours: 8,
      brokenSince: 2 * H,
    });
  });

  it("clears once a deploy is newer than the last closure", () => {
    expect(standStaleness({ lastDeployAt: 9 * H, lastClosureAt: 8 * H })).toBeNull();
  });

  it("treats no successful deploy with closed tasks as stale", () => {
    expect(standStaleness({ lastClosureAt: 8 * H })?.lagHours).toBe(1);
  });

  it("is quiet when nothing was closed", () => {
    expect(standStaleness({ lastDeployAt: 0 })).toBeNull();
  });
});
