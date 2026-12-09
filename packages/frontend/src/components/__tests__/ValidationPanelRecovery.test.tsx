// @vitest-environment jsdom
/**
 * SRC-BUG-547: exercise the panel with the real transport and a lost response.
 *
 * @implements CON-020
 * @implements SRC-BUG-547
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { McpClient } from "@/mcp/McpClient";
import { invalidateElementList } from "@/mcp/elementList";
import { ValidationPanel } from "../ValidationPanel";

const { context } = vi.hoisted(() => ({ context: { client: null as McpClient | null } }));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => context.client }));
const action = ["run", "validate"].join("_");
const prior = { passed: false, errors: [{ message: "Retained issue" }], warnings: [] };
const complete = { passed: true, errors: [], warnings: [] };
let container: HTMLDivElement;
let root: Root;
let requests: Array<{ id: string; signal: AbortSignal }>;
let lateResponse: (value: Response) => void;

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const response = (value: unknown) => ({ ok: true, json: async () => ({ result: {
  content: [{ type: "text", text: JSON.stringify(value) }],
} }) }) as Response;
const button = () => container.querySelector<HTMLButtonElement>('button[data-spec-id="WID-058"]')!;
async function click(node: HTMLElement) { await act(async () => { node.click(); }); }
async function mount() {
  await act(async () => {
    root = createRoot(container);
    root.render(<ValidationPanel />);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  invalidateElementList();
  sessionStorage.clear();
  context.client = new McpClient("/api/mcp", "/project");
  requests = [];
  vi.stubGlobal("fetch", vi.fn((_url, options) => {
    const body = JSON.parse(options.body);
    if (body.params.name === "list_all_elements") return Promise.resolve(response({ elements: [] }));
    if (body.params.name !== action) throw new Error(`Unexpected tool ${body.params.name}`);
    requests.push({ id: body.params.arguments.request_id, signal: options.signal });
    if (requests.length === 1) return Promise.resolve(response(prior));
    if (requests.length === 2) return new Promise<Response>((resolve) => { lateResponse = resolve; });
    return Promise.resolve(response(complete));
  }));
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("ends a stalled wait at 10 seconds, retains data for 65 seconds and reuses identity after remount", async () => {
  await mount();
  expect(requests).toHaveLength(0);
  await click(button());
  expect(container.textContent).toContain("Retained issue");
  await click(button());
  expect(button().disabled).toBe(true);
  await act(async () => { await vi.advanceTimersByTimeAsync(9_999); });
  expect(button().disabled).toBe(true);
  await act(async () => { await vi.advanceTimersByTimeAsync(1); });
  expect(button().disabled).toBe(false);
  expect(button().textContent).toBe("Retry validation");
  expect(container.querySelector('[role="alert"]')?.textContent).toContain("wait limit exceeded");
  await act(async () => { await vi.advanceTimersByTimeAsync(55_000); });
  expect(requests).toHaveLength(2);
  expect(requests[1].signal.aborted).toBe(true);
  expect(container.textContent).toContain("Retained issue");
  act(() => root.unmount());
  await mount();
  expect(requests).toHaveLength(2);
  expect(button().textContent).toBe("Retry validation");
  expect(container.textContent).toContain("Retained issue");
  await click(button());
  expect(requests[2].id).toBe(requests[1].id);
  expect(requests[1].id).not.toBe(requests[0].id);
  expect(container.textContent).toContain("All checks passed");
  await act(async () => { lateResponse(response(prior)); });
  expect(container.textContent).not.toContain("Retained issue");
});

it("Stop waiting aborts only the wait and retry reuses the same request", async () => {
  await mount();
  await click(button());
  await click(button());
  const stop = Array.from(container.querySelectorAll("button")).find((b) => b.textContent === "Stop waiting")!;
  await click(stop);
  expect(requests[1].signal.aborted).toBe(true);
  expect(button().disabled).toBe(false);
  expect(container.textContent).toContain("Retained issue");
  await click(button());
  expect(requests[2].id).toBe(requests[1].id);
  expect(container.textContent).toContain("All checks passed");
  await act(async () => { await vi.advanceTimersByTimeAsync(65_000); });
  expect(requests).toHaveLength(3);
  expect(container.textContent).toContain("All checks passed");
});
