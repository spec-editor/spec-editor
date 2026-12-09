// @vitest-environment jsdom
/**
 * @implements WID-108 — no project name/logo configured: the ticker is not
 * rendered and the matrix stays in the permanent left panel.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { invalidateElementList } from "@/mcp/elementList";
import Home from "@/pages/index";

const { mcp, callToolJson, listTools } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  const listTools = vi.fn();
  return { callToolJson, listTools, mcp: { initialize: vi.fn(), callToolJson, listTools } };
});

vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => {} }));
vi.mock("@/components/MermaidDiagram", () => ({ MermaidDiagram: () => null }));
vi.mock("@/components/sidebar/Sidebar", () => ({
  Sidebar: () => <div data-spec-id="WID-014" />,
}));
vi.mock("@/components/ElementDetail", () => ({ ElementDetail: () => null }));
vi.mock("@/components/ValidationPanel", () => ({ ValidationPanel: () => null }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root | undefined;

beforeEach(() => {
  vi.stubGlobal("matchMedia", vi.fn((media: string) => ({
    matches: false, media, addEventListener: vi.fn(), removeEventListener: vi.fn(),
  })));
  invalidateElementList();
  window.localStorage.clear();
  window.history.replaceState(null, "", "/");
  callToolJson.mockReset();
  callToolJson.mockImplementation(async (tool: string) => {
    if (tool === "get_methodology") return { aspects: [] };
    if (tool === "list_questions") return { questions: [] };
    return {};
  });
  listTools.mockReset();
  listTools.mockResolvedValue([{ name: "write_element" }]);
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("project ticker (WID-108)", () => {
  it("project ticker absent without project name", async () => {
    callToolJson.mockImplementation(async (tool: string) => {
      if (tool === "get_methodology") return { name: "waterfall", aspects: [] };
      if (tool === "list_questions") return { questions: [] };
      return {};
    });
    await act(async () => {
      root = createRoot(container);
      root.render(<Home />);
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
      await new Promise((r) => setTimeout(r, 0));
    });

    expect(container.querySelector('[data-testid="project-ticker"]')).toBeNull();
    const left = container.querySelector(".panel-left")!;
    expect(left.querySelector(':scope > .axis-matrix-corner')).not.toBeNull();
    expect(left.querySelector(".sidebar-drawer-header")).toBeNull();
  });
});
