// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { RunInteractionView } from "../InteractionView";

const { callToolJson, mcp } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mcp: { callToolJson, listTools: vi.fn() } };
});
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/elementList", () => ({ fetchElementList: async () => ({ elements: [] }) }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: ReturnType<typeof createRoot> | undefined;
let container: HTMLDivElement;
afterEach(async () => {
  if (root) await act(async () => root!.unmount());
  root = undefined;
  container?.remove();
  callToolJson.mockReset();
  window.history.replaceState({}, "", "/?window=24h");
});

const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
};
const mount = async () => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root!.render(<RunInteractionView selectedId={null} onSelect={() => {}} window="24h" setViewMode={() => {}} />));
};

// @implements REQ-099
// @implements REQ-099#AC-7
it("reads the bounded initial sample once even when more events exist and the view rerenders", async () => {
  const first = deferred<{ events: Array<{ run_id: string; element_id: string; ts: string }>; next_cursor: number }>();
  callToolJson.mockReturnValue(first.promise);
  await mount();
  const runtimeCalls = () => callToolJson.mock.calls.filter(([tool]) => tool === "query_runtime");
  expect(runtimeCalls()).toHaveLength(1);
  expect(runtimeCalls()[0][1]).toMatchObject({ limit: 400, since: expect.any(String) });
  await act(async () => first.resolve({ events: [{ run_id: "RUN-A", element_id: "UI-A", ts: "2026-10-17T10:00:00Z" }], next_cursor: 400 }));
  await act(async () => root!.render(<RunInteractionView selectedId={null} onSelect={() => {}} window="24h" setViewMode={() => {}} />));
  expect(runtimeCalls()).toHaveLength(1);
});

it("ignores a superseded window read without requesting another page", async () => {
  const first = deferred<{ events: []; next_cursor: number }>();
  callToolJson.mockReturnValueOnce(first.promise).mockResolvedValue({ events: [], next_cursor: null });
  await mount();
  window.history.replaceState({}, "", "/?window=7d");
  await act(async () => root!.render(<RunInteractionView selectedId={null} onSelect={() => {}} window="7d" setViewMode={() => {}} />));
  await act(async () => first.resolve({ events: [], next_cursor: 2 }));
  expect(callToolJson.mock.calls.filter(([tool]) => tool === "query_runtime")).toHaveLength(2);
});
