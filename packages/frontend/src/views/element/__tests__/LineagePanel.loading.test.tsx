// @vitest-environment jsdom
/** @implements COM-515 — a shared lineage batch has a local deadline and retry. */
import { act, Profiler } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ViewCard } from "@/components/ViewCard";
import { McpClient } from "@/mcp/McpClient";
import { fetchElementList, invalidateElementList } from "@/mcp/elementList";
import { elementUpdateChannel } from "@/mcp/elementUpdateChannel";
import { LineagePanel } from "../LineagePanel";

const { mcp, callToolJson } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mcp: { callToolJson } };
});
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const batch = { elements: [
  { id: "PARENT", children: ["CHILD"] },
  { id: "CHILD", title: "Batched child", parent: "PARENT" },
] };
let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.useFakeTimers();
  invalidateElementList();
  elementUpdateChannel.reset();
  callToolJson.mockReset();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  invalidateElementList();
  elementUpdateChannel.reset();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

async function mount(elementId = "PARENT") {
  await act(async () => {
    root.render(<><ViewCard elementId={elementId} /><LineagePanel elementId={elementId} /></>);
  });
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
}

it.each(["error", "json-error", "timeout"])("names a lineage batch %s without delaying the card and retries once for every child", async (mode) => {
  let late!: (value: unknown) => void;
  callToolJson.mockImplementation(async (tool) => {
    if (tool === "load_card") return { content: "Ready aggregate" };
    if (mode === "error") throw new Error("tree source unavailable");
    if (mode === "json-error") return { error: "tree source unavailable" };
    return new Promise((resolve) => { late = resolve; });
  });
  await mount();
  expect(container.querySelector('[data-view-card-id]')?.textContent).toContain("Ready aggregate");
  if (mode === "timeout") {
    expect(container.querySelector('[data-testid="lineage-panel"] .spinner')).not.toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
  }
  const panel = container.querySelector('[data-testid="lineage-panel"]')!;
  expect(panel.querySelector(".error-state")?.textContent).toContain("list_all_elements");
  expect(panel.querySelector(".spinner")).toBeNull();
  callToolJson.mockResolvedValue(batch);
  await act(async () => {
    (panel.querySelector(".error-state button") as HTMLButtonElement).click();
  });
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  expect(panel.querySelector('[data-testid="lineage-children"]')?.textContent).toContain("Batched child");
  expect(panel.querySelector(".error-state")).toBeNull();
  if (mode === "timeout") {
    await act(async () => { late({ elements: [] }); });
    expect(panel.textContent).toContain("Batched child");
  }
  expect(callToolJson.mock.calls.filter(([tool]) => tool === "list_all_elements")).toHaveLength(2);
  expect(callToolJson.mock.calls.filter(([tool]) => tool === "load_card")).toHaveLength(1);
  expect(callToolJson.mock.calls.filter(([tool]) => tool === "element_view")).toHaveLength(0);
});

it("shares a pending batch across lineage panels without cancelling another reader on unmount", async () => {
  let finish!: (value: unknown) => void;
  callToolJson.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
  await act(async () => {
    root.render(<><LineagePanel key="parent" elementId="PARENT" /><LineagePanel key="child" elementId="CHILD" /></>);
  });
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  expect(callToolJson).toHaveBeenCalledTimes(1);
  await act(async () => {
    root.render(<LineagePanel key="child" elementId="CHILD" />);
    finish(batch);
  });
  expect(container.querySelector('[data-testid="lineage-parents"]')?.textContent).toContain("PARENT");
  expect(container.querySelector(".spinner")).toBeNull();
  expect(callToolJson).toHaveBeenCalledTimes(1);
});

it("starts a fresh shared batch after every timeout, including a timed-out retry", async () => {
  const pending: Array<(value: unknown) => void> = [];
  callToolJson.mockImplementation((tool) => {
    if (tool === "load_card") return Promise.resolve({ content: "Ready aggregate" });
    if (pending.length < 2) return new Promise((resolve) => { pending.push(resolve); });
    return Promise.resolve(batch);
  });
  await mount();
  const panel = container.querySelector('[data-testid="lineage-panel"]')!;
  for (let attempt = 0; attempt < 2; attempt++) {
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    expect(panel.querySelector(".error-state")?.textContent).toContain("list_all_elements");
    expect(panel.querySelector(".spinner")).toBeNull();
    await act(async () => { (panel.querySelector(".error-state button") as HTMLButtonElement).click(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "list_all_elements")).toHaveLength(attempt + 2);
  }
  expect(panel.querySelector('[data-testid="lineage-children"]')?.textContent).toContain("Batched child");
  expect(panel.querySelector(".error-state")).toBeNull();
  // Both abandoned requests can still answer for their other readers;
  // neither may replace the newest rows, locally or in the shared cache.
  await act(async () => { for (const finish of pending) finish({ elements: [] }); });
  await act(async () => {
    root.render(<><ViewCard elementId="PARENT" /><LineagePanel elementId="CHILD" /></>);
  });
  expect(container.querySelector('[data-testid="lineage-parents"]')?.textContent).toContain("PARENT");
  expect(callToolJson.mock.calls.filter(([tool]) => tool === "list_all_elements")).toHaveLength(3);
  expect(callToolJson.mock.calls.filter(([tool]) => tool === "load_card")).toHaveLength(1);
  expect(callToolJson.mock.calls.filter(([tool]) => tool === "element_view")).toHaveLength(0);
});

it.each(["tree", "full"])("retries an unanswered %s batch through the real MCP client without reusing its stalled transport", async (fields) => {
  const client = new McpClient("/api/mcp");
  const pending: Array<(response: Response) => void> = [];
  const signals: AbortSignal[] = [];
  let reads = 0;
  const response = (data: unknown) => ({
    ok: true,
    json: async () => ({ result: { content: [{ type: "text", text: JSON.stringify(data) }] } }),
  }) as Response;
  vi.stubGlobal("fetch", vi.fn((_url, options) => {
    const request = JSON.parse(options.body);
    if (request.params.name === "load_card") return Promise.resolve(response({ content: "Ready aggregate" }));
    reads++;
    signals.push(options.signal);
    if (reads <= 2) return new Promise<Response>((resolve) => { pending.push(resolve); });
    return Promise.resolve(response(batch));
  }));
  callToolJson.mockImplementation(client.callToolJson.bind(client));
  // A full-list reader can own the first request too. Retrying lineage must
  // detach from either shared request without cancelling that reader.
  const otherReader = fields === "full" ? fetchElementList(mcp) : undefined;
  await mount();
  const panel = container.querySelector('[data-testid="lineage-panel"]')!;
  for (let attempt = 0; attempt < 2; attempt++) {
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    expect(panel.querySelector(".error-state")?.textContent).toContain("list_all_elements");
    expect(panel.querySelector(".spinner")).toBeNull();
    expect(container.querySelector('[data-view-card-id]')?.textContent).toContain("Ready aggregate");
    await act(async () => { (panel.querySelector(".error-state button") as HTMLButtonElement).click(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(reads).toBe(attempt + 2);
  }
  expect(panel.textContent).toContain("Batched child");
  expect(signals.every((signal) => !signal.aborted)).toBe(true);
  await act(async () => { for (const finish of pending) finish(response({ elements: [] })); });
  if (otherReader) expect(await otherReader).toEqual({ elements: [] });
  expect(panel.textContent).toContain("Batched child");
  expect(panel.querySelector(".error-state, .spinner")).toBeNull();
  expect(callToolJson.mock.calls.filter(([tool]) => tool === "load_card")).toHaveLength(1);
});

it("shows a shared full-list JSON error in lineage and retries without reloading the aggregate", async () => {
  let finish!: (value: unknown) => void;
  callToolJson.mockImplementation((tool) => tool === "load_card"
    ? Promise.resolve({ content: "Ready aggregate" })
    : new Promise((resolve) => { finish = resolve; }));
  const full = fetchElementList(mcp).catch((error: Error) => error.message);
  await mount();
  await act(async () => { finish({ error: "model summary unavailable" }); });
  expect(await full).toBe("model summary unavailable");
  expect(container.querySelector('[data-view-card-id]')?.textContent).toContain("Ready aggregate");
  const panel = container.querySelector('[data-testid="lineage-panel"]')!;
  expect(panel.querySelector(".error-state")?.textContent).toContain("list_all_elements: model summary unavailable");
  expect(panel.querySelector(".spinner")).toBeNull();
  expect(callToolJson.mock.calls.filter(([tool]) => tool === "list_all_elements")).toHaveLength(1);

  callToolJson.mockResolvedValue(batch);
  await act(async () => { (panel.querySelector(".error-state button") as HTMLButtonElement).click(); });
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  expect(panel.querySelector('[data-testid="lineage-children"]')?.textContent).toContain("Batched child");
  expect(panel.querySelector(".error-state")).toBeNull();
  expect(callToolJson.mock.calls.filter(([tool]) => tool === "list_all_elements")).toHaveLength(2);
  expect(callToolJson.mock.calls.filter(([tool]) => tool === "load_card")).toHaveLength(1);
});

it("gives a newly selected element its own deadline after a timeout", async () => {
  let finish!: (value: unknown) => void;
  callToolJson.mockImplementation((tool) => tool === "load_card"
    ? Promise.resolve({ content: "Ready aggregate" })
    : new Promise((resolve) => { finish = resolve; }));
  await mount();
  await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
  expect(container.querySelector('[data-testid="lineage-panel"] .error-state')).not.toBeNull();
  await mount("CHILD");
  expect(container.querySelector('[data-testid="lineage-panel"] .error-state')).toBeNull();
  await act(async () => { finish(batch); });
  expect(container.querySelector('[data-testid="lineage-parents"]')?.textContent).toContain("PARENT");
  expect(callToolJson.mock.calls.filter(([tool]) => tool === "list_all_elements")).toHaveLength(1);
});

it("refreshes every child in one batch only when the selected element is named", async () => {
  let version = 0;
  callToolJson.mockImplementation(async (tool) => {
    if (tool === "load_card") return { content: "Ready aggregate" };
    version++;
    return { elements: batch.elements.map((row) => ({ ...row, title: `Version ${version}` })) };
  });
  await mount();
  const panel = container.querySelector('[data-testid="lineage-panel"]')!;
  expect(panel.textContent).toContain("Version 1");
  await act(async () => {
    elementUpdateChannel.apply_journal_event({ elements: ["CHILD", "OTHER"] });
    await vi.advanceTimersByTimeAsync(600);
  });
  expect(version).toBe(1);
  for (let i = 0; i < 10; i++) {
    await act(async () => {
      elementUpdateChannel.apply_journal_event({ elements: ["PARENT"] });
      await vi.advanceTimersByTimeAsync(100);
    });
  }
  await act(async () => { await vi.advanceTimersByTimeAsync(10); });
  expect(version).toBe(3);
  expect(panel.textContent).toContain("Version 3");
  expect(panel.querySelector(".spinner")).toBeNull();
  expect(callToolJson.mock.calls.filter(([tool]) => tool === "element_view")).toHaveLength(0);
});

it.each(["success", "error", "timeout"])("keeps updates received during a lineage load that ends in %s", async (outcome) => {
  let finish!: (value: unknown) => void;
  let reads = 0;
  callToolJson.mockImplementation((tool) => {
    if (tool === "load_card") return Promise.resolve({ content: "Ready aggregate" });
    if (++reads === 1) return new Promise((resolve) => { finish = resolve; });
    return Promise.resolve(batch);
  });
  await mount();
  for (let i = 0; i < 10; i++) {
    await act(async () => {
      elementUpdateChannel.apply_journal_event({ elements: ["PARENT"] });
      await vi.advanceTimersByTimeAsync(100);
    });
  }
  expect(reads).toBe(1);
  await act(async () => {
    if (outcome === "timeout") await vi.advanceTimersByTimeAsync(2000);
    else finish(outcome === "error" ? { error: "summary source unavailable" } : { elements: [] });
  });
  const panel = container.querySelector('[data-testid="lineage-panel"]')!;
  expect(panel.querySelector(".spinner")).toBeNull();
  if (outcome !== "success") expect(panel.querySelector(".error-state")?.textContent).toContain("list_all_elements");
  // The tree batch defers its fetch by one task to share full-list reads.
  await act(async () => { await vi.advanceTimersByTimeAsync(501); });
  expect(reads).toBe(2);
  expect(panel.textContent).toContain("Batched child");
  expect(panel.querySelector(".error-state")).toBeNull();
  if (outcome === "timeout") {
    await act(async () => { finish({ elements: [] }); });
    expect(panel.textContent).toContain("Batched child");
  }
});

it.each([false, true])("spaces lineage redraws by 500 ms under response jitter (source errors: %s)", async (errors) => {
  const renders: number[] = [];
  let reads = 0;
  callToolJson.mockImplementation(() => new Promise((resolve, reject) => {
    const version = ++reads;
    setTimeout(() => {
      if (errors && version % 2 === 0) reject(new Error(`summary unavailable (${version})`));
      else resolve({ elements: batch.elements.map((row) => ({ ...row, title: `Version ${version}` })) });
    }, version % 2 ? 80 : 440);
  }));
  await act(async () => {
    root.render(<Profiler id="lineage" onRender={() => renders.push(Date.now())}>
      <LineagePanel elementId="PARENT" />
    </Profiler>);
  });
  await act(async () => { await vi.advanceTimersByTimeAsync(200); });
  renders.length = 0;
  for (let i = 0; i < 30; i++) {
    await act(async () => {
      elementUpdateChannel.apply_journal_event({ elements: ["PARENT"] });
      await vi.advanceTimersByTimeAsync(100);
    });
  }
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  expect(renders.length).toBeGreaterThanOrEqual(3);
  for (let i = 1; i < renders.length; i++) {
    expect(renders[i] - renders[i - 1], JSON.stringify(renders)).toBeGreaterThanOrEqual(500);
  }
});

it("keeps loaded lineage rows visible and ends a hung refresh despite continuous events", async () => {
  let reads = 0;
  callToolJson.mockImplementation((tool) => {
    if (tool === "load_card") return Promise.resolve({ content: "Ready aggregate" });
    return ++reads === 1 ? Promise.resolve(batch) : new Promise(() => {});
  });
  await mount();
  const panel = container.querySelector('[data-testid="lineage-panel"]')!;
  for (let i = 0; i < 40; i++) {
    await act(async () => {
      elementUpdateChannel.apply_journal_event({ elements: ["PARENT"] });
      await vi.advanceTimersByTimeAsync(100);
    });
    expect(panel.textContent).toContain("Batched child");
    expect(panel.querySelector(".spinner")).toBeNull();
  }
  expect(panel.querySelector(".error-state")?.textContent).toContain("list_all_elements");
  expect(panel.querySelector(".error-state button")).not.toBeNull();
  expect(container.querySelector('[data-view-card-id]')?.textContent).toContain("Ready aggregate");
  expect(reads).toBe(2);
});

/** @implements CON-209 */
it("renders a tested lineage row with its own status dot selector distinct from draft and confirmed", async () => {
  callToolJson.mockImplementation(async (tool) =>
    tool === "load_card"
      ? { content: "Ready aggregate" }
      : {
          elements: [
            { id: "PARENT", status: "confirmed", children: ["C-TESTED", "C-DRAFT", "C-CONFIRMED"] },
            { id: "C-TESTED", title: "Tested child", status: "tested", parent: "PARENT" },
            { id: "C-DRAFT", title: "Draft child", status: "draft", parent: "PARENT" },
            { id: "C-CONFIRMED", title: "Confirmed child", status: "confirmed", parent: "PARENT" },
          ],
        },
  );
  await mount();
  const statusOf = (id: string) =>
    container.querySelector<HTMLElement>(`[data-testid="lineage-row"][data-element-id="${id}"] .lineage-status`)!;
  const testedDot = statusOf("C-TESTED");
  expect(testedDot.getAttribute("data-status")).toBe("tested");
  expect(testedDot.getAttribute("aria-label")).toBe("tested");
  expect(testedDot.matches('.lineage-status[data-status="tested"]')).toBe(true);
  expect(testedDot.getAttribute("data-status")).not.toBe(statusOf("C-DRAFT").getAttribute("data-status"));
  expect(testedDot.getAttribute("data-status")).not.toBe(statusOf("C-CONFIRMED").getAttribute("data-status"));
});
