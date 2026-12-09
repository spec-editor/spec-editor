import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { journalReloadChannel } from "@/mcp/journalReloadChannel";

/** @implements COM-395 @implements COM-396 */
describe("journalReloadChannel", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    journalReloadChannel.reset();
  });

  afterEach(() => {
    journalReloadChannel.reset();
    vi.useRealTimers();
  });

  it("coalesces a burst of journal events into a single reload cycle, debounced by >= 2s", async () => {
    const callback = vi.fn();
    journalReloadChannel.subscribe(["elements"], callback);

    for (let i = 0; i < 20; i++) {
      journalReloadChannel.notify({ kind: "element/updated" });
      await vi.advanceTimersByTimeAsync(100); // 20 events over ~2s, one/second-ish burst
    }

    expect(callback).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(2500);
    expect(callback).toHaveBeenCalledTimes(1);
  });

  it("does not start a new cycle before the in-flight one finishes", async () => {
    let resolveFirst: () => void = () => {};
    const first = new Promise<void>((resolve) => {
      resolveFirst = resolve;
    });
    const callback = vi.fn().mockReturnValue(first);
    journalReloadChannel.subscribe(["elements"], callback);

    journalReloadChannel.notify({ kind: "element/updated" });
    await vi.advanceTimersByTimeAsync(2500);
    expect(callback).toHaveBeenCalledTimes(1);

    // Events arriving while the first cycle is still in flight must not
    // trigger a second cycle until the first resolves.
    journalReloadChannel.notify({ kind: "element/updated" });
    await vi.advanceTimersByTimeAsync(5000);
    expect(callback).toHaveBeenCalledTimes(1);

    resolveFirst();
    await Promise.resolve();
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(2500);
    expect(callback).toHaveBeenCalledTimes(2);
  });

  it("only reloads sources that depend on the event's kind", async () => {
    const elementsCb = vi.fn();
    const gatesCb = vi.fn();
    journalReloadChannel.subscribe(["elements"], elementsCb);
    journalReloadChannel.subscribe(["gates"], gatesCb);

    journalReloadChannel.notify({ kind: "environment/updated" });
    await vi.advanceTimersByTimeAsync(2500);

    expect(elementsCb).not.toHaveBeenCalled();
    expect(gatesCb).not.toHaveBeenCalled();
  });

  it("the number of subscribers does not change the number of reload cycles", async () => {
    const callbacks = Array.from({ length: 17 }, () => vi.fn());
    callbacks.forEach((cb) => journalReloadChannel.subscribe(["elements"], cb));

    for (let i = 0; i < 10; i++) {
      journalReloadChannel.notify({ kind: "element/updated" });
    }
    await vi.advanceTimersByTimeAsync(2500);

    callbacks.forEach((cb) => expect(cb).toHaveBeenCalledTimes(1));
  });
});
