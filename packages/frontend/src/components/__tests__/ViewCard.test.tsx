// @vitest-environment jsdom
/**
 * @implements COM-515
 * @implements WID-080
 */
import { act, Profiler } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ViewCard } from "../ViewCard";
import { elementUpdateChannel } from "@/mcp/elementUpdateChannel";

const { callToolJson, mcp } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mcp: { callToolJson } };
});

vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root | undefined;

async function mount(elementId: string) {
  await act(async () => {
    root = createRoot(container);
    root.render(<ViewCard elementId={elementId}>{(d) => <div>{JSON.stringify(d)}</div>}</ViewCard>);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  callToolJson.mockReset();
  elementUpdateChannel.reset();
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
  elementUpdateChannel.reset();
  vi.useRealTimers();
});

describe("ViewCard (COM-515)", () => {
  it("STE-060 replaces a loaded card with one not-found message after removal and recovers after recreation", async () => {
    callToolJson.mockResolvedValue({ available: true, content: "existing" });
    await mount("MOD-007");
    callToolJson.mockResolvedValue({ error: "Element 'MOD-007' not found", error_code: "element_not_found" });
    await act(async () => {
      elementUpdateChannel.notify(["MOD-007"]);
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(container.textContent).toBe("Element MOD-007 not found.");
    expect(container.querySelector("button")).toBeNull();
    expect(container.querySelector('[data-view-card-id]')?.getAttribute("data-view-card-state")).toBe("not-found");
    callToolJson.mockResolvedValue({ available: true, content: "recreated" });
    await act(async () => {
      elementUpdateChannel.notify(["MOD-007"]);
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(container.textContent).toContain("recreated");
    expect(container.querySelector('[data-spec-id="STE-060"]')).toBeNull();
    expect(container.querySelector('[data-view-card-id]')?.getAttribute("data-view-card-state")).toBe("ready");
  });

  // REQ-006 puts data-spec-id on screens/widgets/controls only, so the card
  // carries no COM-515 marker; the one-call contract is what is checked here.
  it("fetches its aggregate with a single load_card call", async () => {
    callToolJson.mockResolvedValue({ available: true, content: "hi" });
    await mount("MOD-007");
    await act(async () => {
      await Promise.resolve();
    });

    expect(callToolJson).toHaveBeenCalledTimes(1);
    expect(callToolJson).toHaveBeenCalledWith("load_card", {
      element_id: "MOD-007",
      window: "24h",
    }, { signal: expect.any(AbortSignal), priority: "high" });
  });

  it.each([
    { elementId: "B", window: "24h", time: "design-time", media: "text" },
    { elementId: "A", window: "7d", time: "design-time", media: "text" },
    { elementId: "A", window: "24h", time: "run-time", media: "text" },
    { elementId: "A", window: "24h", time: "design-time", media: "image" },
  ] as const)("keeps the previous aggregate out of a new card request: %j", async (next) => {
    callToolJson.mockResolvedValueOnce({ content: "previous aggregate" });
    await mount("A");
    const previousSignal = callToolJson.mock.calls[0][2].signal as AbortSignal;
    callToolJson.mockReturnValueOnce(new Promise(() => {}));
    const nextBody = vi.fn((data) => <span>{String(data.content)}</span>);

    await act(async () => {
      root!.render(<ViewCard {...next}>{nextBody}</ViewCard>);
    });

    // Effects run after rendering. Checking only the final DOM would miss a
    // render of A's aggregate through B's body before the new read starts.
    expect(nextBody).not.toHaveBeenCalled();
    expect(container.textContent).not.toContain("previous aggregate");
    expect(previousSignal.aborted).toBe(true);
    expect(callToolJson).toHaveBeenCalledTimes(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    expect(container.querySelector(".error-state")?.textContent).toContain(`load_card(${next.elementId})`);
    callToolJson.mockResolvedValueOnce({ content: "new aggregate" });
    await act(async () => { (container.querySelector(".error-state button") as HTMLButtonElement).click(); });
    expect(container.textContent).toContain("new aggregate");
  });

  it("shows a per-card error without throwing, and retries in place", async () => {
    callToolJson.mockRejectedValueOnce(new Error("boom"));
    await mount("MOD-007");
    await act(async () => {
      await Promise.resolve();
    });

    const errorEl = container.querySelector(".error-state");
    expect(errorEl?.textContent).toContain("boom");

    callToolJson.mockResolvedValueOnce({ available: true, content: "ok" });
    const retryBtn = errorEl!.querySelector("button")!;
    await act(async () => {
      retryBtn.click();
      await Promise.resolve();
    });
    expect(callToolJson).toHaveBeenCalledTimes(2);
    expect(container.textContent).toContain("ok");
  });

  it("ends loading within 3 s with a source-named timeout and a retry that works in place", async () => {
    callToolJson.mockReturnValueOnce(new Promise(() => {}));
    await mount("MOD-007");
    const card = container.querySelector('[data-view-card-id]')!;
    expect(card.getAttribute("data-view-card-state")).toBe("loading");
    expect(card.getAttribute("aria-busy")).toBe("true");
    await act(async () => {
      vi.advanceTimersByTime(3_000);
    });
    const t = container.querySelector('.error-state')!;
    expect(t.textContent).toContain("load_card(MOD-007)");
    expect(card.getAttribute("data-view-card-state")).toBe("error");
    expect(card.getAttribute("aria-busy")).toBe("false");

    callToolJson.mockResolvedValueOnce({ available: true, content: "late-ok" });
    await act(async () => {
      t.querySelector("button")!.click();
      await Promise.resolve();
    });
    expect(container.textContent).toContain("late-ok");
    expect(card.getAttribute("data-view-card-state")).toBe("ready");
  });

  it("refetches only when its own element is mentioned in a coalesced SSE update", async () => {
    callToolJson.mockResolvedValue({ available: true, content: "v1" });
    await mount("MOD-007");
    await act(async () => {
      await Promise.resolve();
    });
    expect(callToolJson).toHaveBeenCalledTimes(1);

    // An update for an unrelated element must not trigger a refetch.
    elementUpdateChannel.notify(["OTHER-1"]);
    await act(async () => {
      vi.advanceTimersByTime(500);
      await Promise.resolve();
    });
    expect(callToolJson).toHaveBeenCalledTimes(1);

    // An update mentioning this card's own element does.
    elementUpdateChannel.notify(["MOD-007"]);
    await act(async () => {
      vi.advanceTimersByTime(500);
      await Promise.resolve();
    });
    expect(callToolJson).toHaveBeenCalledTimes(2);
  });

  it("skips unrelated parent renders but still redraws on its own journal event", async () => {
    callToolJson.mockResolvedValue({ content: "body" });
    const body = vi.fn((data) => <span>{String(data.content)}</span>);
    await act(async () => {
      root = createRoot(container);
      root.render(<ViewCard elementId="A">{body}</ViewCard>);
    });
    expect(body).toHaveBeenCalledTimes(1);
    await act(async () => {
      root!.render(<ViewCard elementId="A">{body}</ViewCard>);
      elementUpdateChannel.apply_journal_event({ elements: ["B"] });
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(body).toHaveBeenCalledTimes(1);
    callToolJson.mockResolvedValue({ content: "updated body" });
    await act(async () => {
      elementUpdateChannel.apply_journal_event({ elements: ["A"] });
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(body).toHaveBeenCalledTimes(2);
  });

  it("isolates a hung card from a sibling, aborts at the deadline and ignores its late answer", async () => {
    let late!: (data: unknown) => void;
    callToolJson.mockImplementation((_tool, args) => args.element_id === "A"
      ? new Promise((resolve) => { late = resolve; })
      : Promise.resolve({ content: "healthy" }));
    await act(async () => {
      root = createRoot(container);
      root.render(<><ViewCard elementId="A" /><ViewCard elementId="B" /></>);
    });
    expect(container.querySelector('[data-element-id="B"]')?.textContent).toContain("healthy");
    await act(async () => { vi.advanceTimersByTime(3000); });
    expect(container.querySelector('[data-element-id="A"]')?.textContent).toContain("load_card(A)");
    expect(callToolJson.mock.calls[0][2].signal.aborted).toBe(true);
    callToolJson.mockResolvedValue({ content: "retried" });
    await act(async () => {
      (container.querySelector('[data-element-id="A"] .error-state button') as HTMLButtonElement).click();
    });
    await act(async () => { late({ content: "obsolete" }); });
    expect(container.textContent).toContain("retried");
    expect(container.textContent).not.toContain("obsolete");
  });

  it("does not overlap slow SSE reloads and times out during refresh too", async () => {
    callToolJson.mockResolvedValueOnce({ content: "initial" });
    await mount("A");
    callToolJson.mockReturnValue(new Promise(() => {}));
    for (let i = 0; i < 20; i++) {
      await act(async () => {
        elementUpdateChannel.apply_journal_event({ elements: ["A"] });
        await vi.advanceTimersByTimeAsync(100);
      });
    }
    expect(callToolJson).toHaveBeenCalledTimes(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
    expect(container.querySelector('.error-state')?.textContent).toContain("load_card(A)");
    expect(container.querySelector('.view-card-updating')?.textContent).toBe("updating…");
  });

  it.each(["error", "timeout"])("WID-080 retains data through repeated %s retries with one counted error", async (outcome) => {
    callToolJson.mockResolvedValueOnce({ content: "previous aggregate" });
    await mount("A");
    const card = container.querySelector('[data-spec-id="WID-080"]')!;
    callToolJson.mockImplementation(() => outcome === "error"
      ? Promise.reject(new Error("source unavailable"))
      : new Promise(() => {}));
    await act(async () => {
      elementUpdateChannel.notify(["A"]);
      await vi.advanceTimersByTimeAsync(500);
    });
    if (outcome === "timeout") {
      await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    }
    expect(card.textContent).toContain("previous aggregate");
    expect(card.querySelector('.error-state')?.textContent).toContain("Attempts: 1");

    let finish!: (data: unknown) => void;
    callToolJson.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    await act(async () => { (card.querySelector('.error-state button') as HTMLButtonElement).click(); });
    expect(card.getAttribute("data-view-card-state")).toBe("updating");
    expect(card.getAttribute("aria-busy")).toBe("true");
    expect(card.querySelector('.view-card-updating')?.textContent).toBe("updating…");
    expect(card.textContent).toContain("previous aggregate");
    expect(card.querySelectorAll('[role="alert"]')).toHaveLength(1);
    expect(card.querySelector('.loading-state')).toBeNull();
    await act(async () => {
      if (outcome === "timeout") await vi.advanceTimersByTimeAsync(3000);
      else finish({ error: "source unavailable" });
    });
    expect(card.querySelectorAll('[role="alert"]')).toHaveLength(1);
    expect(card.querySelector('.error-state')?.textContent).toContain("Attempts: 2");

    // The automatic retry has the same retained-data behavior as the button.
    callToolJson.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    expect(card.getAttribute("data-view-card-state")).toBe("updating");
    expect(card.textContent).toContain("previous aggregate");
    expect(card.querySelector('.view-card-updating')?.textContent).toBe("updating…");
    await act(async () => { finish({ content: "fresh aggregate" }); });
    expect(card.textContent).toContain("fresh aggregate");
    expect(card.getAttribute("data-view-card-state")).toBe("ready");
    expect(card.querySelector('.error-state, .view-card-updating')).toBeNull();

    callToolJson.mockRejectedValueOnce(new Error("source unavailable"));
    await act(async () => {
      elementUpdateChannel.notify(["A"]);
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(card.querySelector('.error-state')?.textContent).toContain("Attempts: 1");
  });

  it("rejects source errors returned as JSON instead of rendering them as card data", async () => {
    callToolJson.mockResolvedValue({ error: "task_records: corrupt projection" });
    await mount("A");
    expect(container.querySelector('.error-state')?.textContent).toContain("task_records");
  });

  it.each(["error", "not-found", "timeout"])("keeps an event received during a load that ends in %s", async (outcome) => {
    let finish!: (data: unknown) => void;
    callToolJson.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    callToolJson.mockResolvedValue({ content: "fresh after journal event" });
    await mount("A");
    await act(async () => {
      elementUpdateChannel.apply_journal_event({ elements: ["A"] });
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(callToolJson).toHaveBeenCalledTimes(1);
    await act(async () => {
      if (outcome === "timeout") await vi.advanceTimersByTimeAsync(2500);
      else finish(outcome === "not-found"
        ? { error: "Element 'A' not found", error_code: "element_not_found" }
        : { error: "delivery_state unavailable" });
    });
    expect(container.textContent).toContain(outcome === "not-found" ? "Element A not found" : "load_card(A)");
    await act(async () => { await vi.advanceTimersByTimeAsync(500); });
    expect(callToolJson).toHaveBeenCalledTimes(2);
    expect(container.textContent).toContain("fresh after journal event");
  });

  it("shows source errors and retry when a previously missing element cannot be read", async () => {
    callToolJson.mockResolvedValueOnce({ error: "Element 'A' not found", error_code: "element_not_found" });
    await mount("A");
    callToolJson.mockRejectedValueOnce(new Error("element_versions: storage unavailable"));
    await act(async () => {
      elementUpdateChannel.apply_journal_event({ elements: ["A"] });
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(container.querySelector('.error-state')?.textContent).toContain("element_versions");
    expect(container.querySelector('.error-state button')).not.toBeNull();
    callToolJson.mockResolvedValueOnce({ content: "readable again" });
    await act(async () => { (container.querySelector('.error-state button') as HTMLButtonElement).click(); });
    expect(container.textContent).toContain("readable again");
  });

  it("keeps a slow card's trailing refresh local to that card", async () => {
    const pending: Array<(data: unknown) => void> = [];
    callToolJson.mockImplementation((_tool, args) => args.window === "7d"
      ? new Promise((resolve) => { pending.push(resolve); })
      : Promise.resolve({ content: "fast" }));
    await act(async () => {
      root = createRoot(container);
      root.render(<><ViewCard elementId="A" /><ViewCard elementId="A" window="7d" /></>);
    });
    elementUpdateChannel.apply_journal_event({ elements: ["A"] });
    await act(async () => { await vi.advanceTimersByTimeAsync(500); });
    expect(callToolJson).toHaveBeenCalledTimes(3);
    await act(async () => { pending.shift()!({ content: "slow" }); });
    await act(async () => { await vi.advanceTimersByTimeAsync(500); });
    expect(callToolJson.mock.calls.filter(([, args]) => args.window === "24h")).toHaveLength(2);
    expect(callToolJson.mock.calls.filter(([, args]) => args.window === "7d")).toHaveLength(2);
    await act(async () => { pending.shift()!({ content: "fresh" }); });
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(callToolJson).toHaveBeenCalledTimes(4);
  });

  it.each(["none", "intermittent", "initial"])("publishes at most two card renders per second with varying latency (source errors: %s)", async (sourceErrors) => {
    const renders: number[] = [];
    let version = 0;
    callToolJson.mockImplementation(() => new Promise((resolve, reject) => {
      const next = ++version;
      setTimeout(() => {
        if (sourceErrors === "initial" || (sourceErrors === "intermittent" && next % 2 === 0)) reject(new Error(`delivery_state unavailable (${next})`));
        else resolve({ content: `v${next}` });
      }, next % 2 ? 80 : 440);
    }));
    await act(async () => {
      root = createRoot(container);
      root.render(<Profiler id="card" onRender={() => renders.push(Date.now())}>
        <ViewCard elementId="A">{(data) => <span>{String(data.content)}</span>}</ViewCard>
      </Profiler>);
      await vi.advanceTimersByTimeAsync(100);
    });
    // Allow the initial request to settle before measuring journal updates.
    await act(async () => { await vi.advanceTimersByTimeAsync(100); });
    renders.length = 0;
    for (let i = 0; i < 30; i++) {
      elementUpdateChannel.apply_journal_event({ elements: ["A"] });
      await act(async () => { await vi.advanceTimersByTimeAsync(100); });
    }
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(renders.length).toBeGreaterThanOrEqual(3);
    for (let i = 1; i < renders.length; i++) {
      expect(renders[i] - renders[i - 1], JSON.stringify(renders)).toBeGreaterThanOrEqual(500);
    }
  });
});
