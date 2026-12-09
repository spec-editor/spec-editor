// @vitest-environment jsdom
/**
 * WID-059 AC-1: a validation issue row whose element id resolves against
 * the current model is a working link — clicking it opens that element in
 * the Element Detail panel and highlights it in the tree, without leaving
 * the current section/view. A row whose id does NOT resolve is never a
 * link at all (no dead controls).
 *
 * @implements WID-059
 *
 * This mounts the real shell page (`pages/index.tsx`) with the real
 * `ValidationPanel` (the component under test) wired through the real
 * `handleElementSelect` — the same navigation path the App bar/tree use.
 * `Sidebar` and `ElementDetail` are replaced with thin probes that surface
 * the props they'd use to render the tree highlight / detail panel, so the
 * test can assert on the wiring without depending on `ElementTree`'s own
 * DOM (covered separately). `MermaidDiagram` is mocked out — irrelevant to
 * this flow and heavy to render.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { invalidateElementList } from "@/mcp/elementList";
import { registerSpecSection } from "@/shell/specSection";
import { VIEW_MODE_STORAGE_KEY } from "@/components/ViewSwitcher";
import Home from "@/pages/index";

const { mcp, callToolJson, listTools } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  const listTools = vi.fn();
  return {
    callToolJson,
    listTools,
    mcp: { initialize: vi.fn(async () => {}), callToolJson, listTools },
  };
});

vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => {} }));
vi.mock("@/components/MermaidDiagram", () => ({ MermaidDiagram: () => null }));

// Thin probes standing in for the real tree/detail surfaces — they render
// only what this test needs to observe: which element id they were handed.
vi.mock("@/components/sidebar/Sidebar", () => ({
  Sidebar: ({ selectedElementId }: { selectedElementId: string | null }) => (
    <div data-testid="mock-sidebar" data-selected={selectedElementId ?? ""} />
  ),
}));
vi.mock("@/components/ElementDetail", () => ({
  ElementDetail: ({ elementId }: { elementId: string }) => (
    <div data-testid="mock-detail" data-element-id={elementId} />
  ),
}));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

registerSpecSection();

const KNOWN_ELEMENT = { id: "REQ-001", aspect: "requirements" };
const UNKNOWN_ID = "REQ-999";

let container: HTMLDivElement;
let root: Root | undefined;

async function flush() {
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
    await new Promise((r) => setTimeout(r, 0));
  });
}

async function mount() {
  await act(async () => {
    root = createRoot(container);
    root.render(<Home />);
  });
  await flush();
}

function click(el: Element) {
  act(() => {
    el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  });
}

function validateButton(): HTMLButtonElement {
  return Array.from(container.querySelectorAll("button")).find((b) =>
    /validate/i.test(b.textContent || ""),
  ) as HTMLButtonElement;
}

beforeEach(() => {
  // Each test is its own page load: REQ-038's shared
  // `list_all_elements` result is cached until invalidated.
  invalidateElementList();
  window.localStorage.clear();
  // Land straight on Diagram/Spec — the section this flow must stay in.
  // REQ-193: the root always opens Inbox; a named view in the address restores the stored tab.
  window.localStorage.setItem(VIEW_MODE_STORAGE_KEY, "diagram");
  window.history.replaceState(null, "", "/?view=diagram");

  callToolJson.mockReset();
  callToolJson.mockImplementation(async (tool: string) => {
    if (tool === "get_methodology") {
      return { aspects: [{ name: "requirements", title: "Requirements" }] };
    }
    if (tool === "list_questions") return { questions: [] };
    if (tool === "list_all_elements") return { elements: [KNOWN_ELEMENT] };
    if (tool === "run_metrics") {
      return {
        total_elements: 1,
        coverage_ratio: 1,
        orphan_elements: 0,
        cross_aspect_relationships: 0,
        aspects: { requirements: 1 },
      };
    }
    if (tool === ["run", "validate"].join("_")) {
      return {
        passed: false,
        errors: [
          { element_id: KNOWN_ELEMENT.id, message: "Missing acceptance criteria" },
        ],
        warnings: [
          { element_id: UNKNOWN_ID, message: "Dangling reference to a removed element" },
        ],
      };
    }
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
});

describe("Validation issue rows link to their element (WID-059)", () => {
  it("an existing-id row opens the element and highlights it in the tree, staying on the same section; an unknown-id row is never a link", async () => {
    await mount();
    expect(container.querySelector('[data-testid="view-diagram"]')).not.toBeNull();

    click(validateButton());
    await flush();
    // The dashboard opens on Metrics; the issue rows live on the Issues tab.
    click(
      Array.from(container.querySelectorAll("button")).find((b) =>
        /^Issues/.test(b.textContent?.trim() || ""),
      ) as HTMLButtonElement,
    );
    await flush();

    // Both rows are present: the known id's link and the unknown id's plain text.
    expect(container.textContent).toContain(KNOWN_ELEMENT.id);
    expect(container.textContent).toContain(UNKNOWN_ID);

    // Only the resolvable row is rendered as a link/control.
    const links = container.querySelectorAll('[data-spec-id="WID-059"]');
    expect(links).toHaveLength(1);
    expect((links[0] as HTMLElement).textContent).toBe(KNOWN_ELEMENT.id);

    // The unknown id never got a clickable element of its own.
    const unknownButton = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent === UNKNOWN_ID,
    );
    expect(unknownButton).toBeUndefined();

    // No detail panel yet — nothing has been navigated to.
    expect(container.querySelector('[data-testid="mock-detail"]')).toBeNull();

    // Click the working link (existing id).
    click(links[0]);
    await flush();

    // Element Detail panel opens on that element...
    const detail = container.querySelector('[data-testid="mock-detail"]');
    expect(detail?.getAttribute("data-element-id")).toBe(KNOWN_ELEMENT.id);
    // ...and the tree highlight follows the same id.
    const sidebar = container.querySelector('[data-testid="mock-sidebar"]');
    expect(sidebar?.getAttribute("data-selected")).toBe(KNOWN_ELEMENT.id);
    // ...without leaving the current section/view (Design × Text stays
    // selected; the element's text replaces the dashboard).
    for (const axis of ["time-design", "media-text"]) {
      expect(
        container.querySelector(`[data-testid="axis-${axis}"]`)?.getAttribute("aria-selected"),
      ).toBe("true");
    }
  });
});
