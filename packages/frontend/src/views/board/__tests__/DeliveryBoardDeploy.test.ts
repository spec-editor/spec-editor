/** @implements CON-073 @implements COM-2922 */
import { describe, it, expect } from "vitest";
import { deployFailingText, parallelismKpiText } from "../DeliveryBoard";

const now = Date.parse("2026-01-01T12:00:00Z");
const base = { signature: "boom", since: "2026-01-01T08:00:00Z", plans_waiting: 0 };

describe("deploy incident row", () => {
  it("deploy incident without recent failure reads resolved", () => {
    expect(deployFailingText({ ...base, last_failed_at: "2026-01-01T10:30:00Z" }, now)).toBe("resolved 90 min ago");
  });
  it("shows the failing row while plans wait or a failure is recent", () => {
    expect(deployFailingText({ ...base, plans_waiting: 2, last_failed_at: "2026-01-01T09:00:00Z" }, now)).toContain("deploy failing: boom since");
    expect(deployFailingText({ ...base, last_failed_at: "2026-01-01T11:30:00Z" }, now)).toContain("0 plans waiting");
  });
});

describe("parallelism KPI bar", () => {
  it("formats mean coders, idle slot share, and all five hold causes", () => {
    const text = parallelismKpiText({
      slots: 6,
      mean_coders_at_once: 2.4,
      idle_slot_share_while_approved_work: 0.35,
      holds_by_cause: {
        element_queue: 12,
        file_hold: 3,
        canary: 4,
        disk: 1,
        promotion: 2,
      },
    });
    expect(text).toContain("2.40/6 mean coders");
    expect(text).toContain("35% idle slots w/ approved work");
    expect(text).toContain("element queue 12");
    expect(text).toContain("file hold 3");
    expect(text).toContain("canary 4");
    expect(text).toContain("disk 1");
    expect(text).toContain("promotion 2");
  });
});
