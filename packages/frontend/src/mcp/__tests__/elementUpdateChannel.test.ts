import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { elementUpdateChannel } from "@/mcp/elementUpdateChannel";

/** @implements COM-515 */
describe("elementUpdateChannel", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    elementUpdateChannel.reset();
  });

  afterEach(() => {
    elementUpdateChannel.reset();
    vi.useRealTimers();
  });

  it("coalesces a burst of events for the same element into one callback within a 500ms window", async () => {
    const callback = vi.fn();
    elementUpdateChannel.subscribe("MOD-007", callback);

    // 10 events/s for 1s
    for (let i = 0; i < 10; i++) {
      elementUpdateChannel.notify(["MOD-007"]);
      await vi.advanceTimersByTimeAsync(100);
    }

    // at most 2 redraws/s (COM-515 AC-1)
    expect(callback).toHaveBeenCalledTimes(2);
  });

  it("only notifies subscribers whose element is actually mentioned", () => {
    const a = vi.fn();
    const b = vi.fn();
    elementUpdateChannel.subscribe("A-1", a);
    elementUpdateChannel.subscribe("B-1", b);

    elementUpdateChannel.notify(["A-1"]);
    vi.advanceTimersByTime(500);

    expect(a).toHaveBeenCalledTimes(1);
    expect(b).not.toHaveBeenCalled();
  });

  it("unsubscribe stops further notifications", () => {
    const callback = vi.fn();
    const unsubscribe = elementUpdateChannel.subscribe("MOD-007", callback);
    unsubscribe();

    elementUpdateChannel.notify(["MOD-007"]);
    vi.advanceTimersByTime(500);

    expect(callback).not.toHaveBeenCalled();
  });
});
