// @vitest-environment jsdom
/**
 * @implements CON-075 (AC-19) — two-column shell: no .appbar-shell, no viewbar,
 * and inside the left column the matrix comes before the element tree.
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

describe("page layout (CON-075 AC-19)", () => {
  it("no appbar-shell, no viewbar; matrix before the tree in the left column", async () => {
    await act(async () => {
      root = createRoot(container);
      root.render(<Home />);
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
      await new Promise((r) => setTimeout(r, 0));
    });

    expect(container.querySelector(".appbar-" + "shell")).toBeNull();
    expect(container.querySelector(".view" + "bar")).toBeNull();

    const left = container.querySelector(".panel-left")!;
    const matrix = left.querySelector('[data-spec-id="CON-075"]')!;
    const tree = left.querySelector('[data-spec-id="WID-014"]')!;
    expect(matrix).not.toBeNull();
    expect(tree).not.toBeNull();
    expect(matrix.compareDocumentPosition(tree) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("keeps focus on the navigation toggle through drawer opening and dismissal (CON-133)", async () => {
    vi.mocked(window.matchMedia).mockImplementation((media: string) => ({
      matches: media === "(max-width: 900px)", media,
      addEventListener: vi.fn(), removeEventListener: vi.fn(),
    } as unknown as MediaQueryList));
    await act(async () => {
      root = createRoot(container);
      root.render(<Home />);
    });

    const toggle = () => container.querySelector<HTMLButtonElement>(".sidebar-drawer-toggle")!;
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 0));
      await new Promise(resolve => setTimeout(resolve, 0));
    });
    for (const dismiss of ["Escape", "backdrop", "button"]) {
      expect(toggle().getAttribute("aria-label")).toBe("Open navigation");
      act(() => toggle().click());
      expect(container.querySelector(".sidebar-drawer-header")?.contains(toggle())).toBe(true);
      expect(toggle().getAttribute("aria-label")).toBe("Close navigation");
      await vi.waitFor(() => expect(document.activeElement).toBe(toggle()));

      act(() => {
        if (dismiss === "Escape") {
          window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
        } else if (dismiss === "backdrop") {
          container.querySelector<HTMLButtonElement>(".sidebar-drawer-backdrop")!.click();
        } else {
          toggle().click();
        }
      });
      expect(container.querySelector(".sidebar-drawer-header")).toBeNull();
      expect(container.querySelector(".sidebar-drawer-backdrop")).toBeNull();
      expect(toggle().getAttribute("aria-label")).toBe("Open navigation");
      await vi.waitFor(() => expect(document.activeElement).toBe(toggle()));
    }
  });
});

describe("nav toggle", () => {
  it("nav toggle labels from catalog", async () => {
    const { uiText } = await import("@/config/uiPresentation");
    expect(uiText("navOpen")).toBe("Open navigation");
    expect(uiText("navClose")).toBe("Close navigation");
  });

  /** @implements COM-2082 — the page never hard-codes the toggle labels. */
  it("nav toggle labels from catalog: pages/index.tsx has no literal label", async () => {
    const { readFileSync } = await import("node:fs");
    const { resolve } = await import("node:path");
    const src = readFileSync(resolve(__dirname, "../../pages/index.tsx"), "utf8");
    expect(src).not.toMatch(/Open navigation|Close navigation/);
  });
});
