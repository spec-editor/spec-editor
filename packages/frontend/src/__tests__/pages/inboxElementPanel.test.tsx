// @vitest-environment jsdom
/** Regression test: Inbox keeps ownInspector for Q-* rows, but opens RightDetailPanel for model element deep links. */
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
vi.mock("@/components/ElementDetail", () => ({
  ElementDetail: ({ elementId, placement }: { elementId: string; placement?: string }) => (
    <div data-testid="element-detail" data-element-id={elementId} data-placement={placement}>
      {elementId}
    </div>
  ),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
registerSpecSection();
registerSection({
  id: "inbox",
  label: "Inbox",
  order: 20,
  views: [
    {
      id: "inbox",
      label: "Inbox",
      tip: "",
      timeAxis: "run",
      mediaAxis: "text",
      ownInspector: true,
      component: () => <p>Inbox content</p>,
    },
  ],
});

let container: HTMLDivElement;
let root: Root;

async function settle() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

async function mount(address: string) {
  window.history.replaceState({}, "", address);
  await act(async () => {
    root = createRoot(container);
    root.render(<Home />);
  });
  await settle();
}

beforeEach(() => {
  vi.stubGlobal(
    "matchMedia",
    vi.fn(() => ({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  );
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

it("opens the Element Detail right panel for a model element deep link on Inbox", async () => {
  await mount("/?time=run&media=text&view=inbox&window=24h&filter=SRC-5025&element=SRC-5025");
  expect(container.textContent).toContain("Inbox content");
  const detail = container.querySelector('[data-testid="element-detail"]');
  expect(detail).not.toBeNull();
  expect(detail?.getAttribute("data-element-id")).toBe("SRC-5025");
  expect(detail?.getAttribute("data-placement")).toBe("panel");
  expect(container.querySelector(".panel-header-title")?.textContent).toBe("Element Detail");
});

it("does not open the Element Detail right panel for a Q-* question deep link on Inbox", async () => {
  await mount("/?view=inbox&element=Q-27002");
  expect(container.textContent).toContain("Inbox content");
  expect(container.querySelector('[data-testid="element-detail"]')).toBeNull();
  expect(container.querySelector(".panel-header-title")).toBeNull();
});
