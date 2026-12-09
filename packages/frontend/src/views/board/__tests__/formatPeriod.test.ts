import { describe, expect, it } from "vitest";
import { formatPeriod } from "../DeliveryColumns";

const local = (d: string, t: string) => new Date(`${d}T${t}:00`).toISOString();

describe("formatPeriod", () => {
  it("shows the date once for a same-day period", () => {
    expect(formatPeriod(local("2026-11-07", "17:27"), local("2026-11-07", "21:56"))).toBe("07.11 17:27 → 21:56");
  });
  it("keeps both dates across days", () => {
    expect(formatPeriod(local("2026-11-06", "23:30"), local("2026-11-07", "00:10"))).toBe("06.11 23:30 → 07.11 00:10");
  });
  it("shows a dash for a missing end", () => {
    expect(formatPeriod(local("2026-11-07", "17:27"), null)).toBe("07.11 17:27 → —");
    expect(formatPeriod(local("2026-11-07", "17:27"))).toBe("07.11 17:27 → —");
  });
});
