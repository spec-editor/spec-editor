/**
 * @implements CON-127
 */
import { describe, expect, it } from "vitest";
import { formatWhen, whenTitle } from "../DeliveryColumns";

const ISO = "2026-10-12T00:13:00Z";

describe("formatWhen", () => {
  it("formats local 24-hour day.month HH:mm", () => {
    const d = new Date(ISO);
    const p = (n: number) => String(n).padStart(2, "0");
    const out = formatWhen(ISO);
    expect(out).toBe(`${p(d.getDate())}.${p(d.getMonth() + 1)} ${p(d.getHours())}:${p(d.getMinutes())}`);
    expect(out).not.toMatch(/AM|PM/);
  });
  it("passes non-timestamps through", () => {
    expect(formatWhen("n/a")).toBe("n/a");
  });
  it("tooltip carries ISO and relative age", () => {
    expect(whenTitle(ISO, Date.parse(ISO) + 37 * 60000)).toBe(`${ISO} (37 min ago)`);
  });
});
