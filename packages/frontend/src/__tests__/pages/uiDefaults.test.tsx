// @vitest-environment jsdom
/** @implements REQ-193 — mount the real page to check URL/state and incoming updates. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import Home from "@/pages/index";
import { invalidateElementList } from "@/mcp/elementList";
import { registerSection } from "@/shell/registry";
import { registerSpecSection } from "@/shell/specSection";

const { mcp, sse } = vi.hoisted(() => ({
  mcp: {
    initialize: vi.fn(async () => {}),
    callToolJson: vi.fn(async () => ({ aspects: [], elements: [], questions: [] })),
    listTools: vi.fn(async () => []),
  },
  sse: { current: {} as { onElementUpdated?: () => void } },
}));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: (callbacks: typeof sse.current) => { sse.current = callbacks; } }));
vi.mock("@/components/sidebar/Sidebar", () => ({ Sidebar: () => null }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
registerSpecSection();
registerSection({
  id: "inbox", label: "Inbox", order: 20,
  views: [{ id: "inbox", label: "Inbox", tip: "", timeAxis: "run", mediaAxis: "text", ownInspector: true, component: () => <p>Inbox content</p> }],
});
registerSection({
  id: "test-runtime", label: "Runtime", order: 30,
  views: [{ id: "run-text", label: "Run log", tip: "", timeAxis: "run", mediaAxis: "text", component: () => <p>Run log content</p> }],
});

let container: HTMLDivElement;
let root: Root;
async function settle() {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
}
async function mount(address: string) {
  window.history.replaceState({}, "", address);
  await act(async () => { root = createRoot(container); root.render(<Home />); });
  await settle();
}
beforeEach(() => {
  vi.stubGlobal("matchMedia", vi.fn(() => ({
    matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn(),
  })));
  invalidateElementList();
  localStorage.clear();
  container = document.createElement("div");
  document.body.appendChild(container);
});
afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  invalidateElementList();
  vi.unstubAllGlobals();
});

it("opens Inbox at the root despite a saved Run log", async () => {
  localStorage.setItem("specEditor.viewMode", "run-text");
  await mount("/");
  expect(container.textContent).toContain("Inbox content");
  expect(container.querySelector('[data-testid="run-text-log"]')).toBeNull();
  expect(new URLSearchParams(location.search).get("view")).toBe("inbox");
});

it("honours a named Run log address regardless of the saved view", async () => {
  localStorage.setItem("specEditor.viewMode", "diagram");
  await mount("/?view=run-text");
  expect(container.querySelector('[data-testid="run-text-log"]')).not.toBeNull();
  expect(new URLSearchParams(location.search).get("view")).toBe("run-text");
});

it("returns to Inbox when browser history reaches the bare root", async () => {
  await mount("/?view=run-text&element=MOD-1");
  await act(async () => {
    history.replaceState({}, "", "/");
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
  await settle();
  expect(container.textContent).toContain("Inbox content");
  const params = new URLSearchParams(location.search);
  expect(params.get("view")).toBe("inbox");
  expect(params.has("element")).toBe(false);
});

it("explains an incoming model update beside its button and clears it after refresh", async () => {
  await mount("/?view=diagram");
  await act(async () => {
    window.dispatchEvent(new MessageEvent("message", { data: { type: "specEditor", event: "elementsChanged" } }));
  });
  const update = [...container.querySelectorAll("button")].find(button => button.textContent?.includes("Update"))!;
  expect(update).toBeDefined();
  expect(container.querySelector(`#${update.getAttribute("aria-describedby")}`)?.textContent).toContain("Model changed since this view loaded.");
  expect(update.dataset.tip).toContain("latest elements");
  await act(async () => { update.click(); });
  expect(container.textContent).not.toContain("Model changed since this view loaded.");
});
