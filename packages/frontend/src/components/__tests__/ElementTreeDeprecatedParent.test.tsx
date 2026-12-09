// @vitest-environment jsdom
/**
 * @implements COM-1306.place_under_hidden_parent — a live child of a hidden
 * deprecated parent is shown under a greyed, non-selectable placeholder
 * carrying the parent's title and «deprecated»; the child stays selectable
 * and is never shown at the root.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { invalidateElementList } from "@/mcp/elementList";
import {
  TREE_EXPANDED_ASPECTS_STORAGE_KEY,
  TREE_EXPANDED_NODES_STORAGE_KEY,
} from "@/components/sidebar/treeModel";
import { ElementTree } from "../ElementTree";

const { mcp, callToolJson } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mcp: { callToolJson } };
});

vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => {} }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const ELEMENTS = [
  { id: "MOD-001", aspect: "modules", element_type: "module", title: "Old exporter", status: "deprecated", parent: null, children: ["COM-001"] },
  { id: "COM-001", aspect: "modules", element_type: "component", title: "CSV writer", status: "draft", parent: "MOD-001", children: [] },
];

let container: HTMLDivElement;
let root: Root | undefined;

const row = (id: string) => container.querySelector(`[data-element-id="${id}"]`);

beforeEach(async () => {
  invalidateElementList();
  window.localStorage.clear();
  window.history.replaceState(null, "", "/");
  window.localStorage.setItem(TREE_EXPANDED_ASPECTS_STORAGE_KEY, JSON.stringify(["modules"]));
  window.localStorage.setItem(TREE_EXPANDED_NODES_STORAGE_KEY, JSON.stringify(["MOD-001"]));
  HTMLElement.prototype.scrollIntoView = vi.fn();
  callToolJson.mockReset();
  callToolJson.mockImplementation(async () => ({ elements: ELEMENTS, unlinked_count: 0, suspect_count: 0 }));
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  root = undefined;
  container.remove();
});

async function mount(onSelectElement: (id: string) => void) {
  await act(async () => {
    root = createRoot(container);
    root.render(<ElementTree onSelectElement={onSelectElement} />);
  });
  for (let i = 0; i < 50 && container.querySelector(".loading-state"); i++) {
    await act(async () => {
      await new Promise((r) => setTimeout(r, 5));
    });
  }
}

describe("ElementTree — deprecated parent placeholder", () => {
  it("deprecated parent placeholder: greyed, titled, marked deprecated and not selectable", async () => {
    const onSelect = vi.fn();
    await mount(onSelect);
    const ph = row("MOD-001")!;
    expect(ph).not.toBeNull();
    expect(ph.getAttribute("data-placeholder")).toBe("deprecated-parent");
    expect(ph.getAttribute("aria-disabled")).toBe("true");
    expect(ph.textContent).toContain("Old exporter");
    expect(ph.querySelector(".element-archived-badge")).not.toBeNull();
    act(() => {
      ph.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("deprecated parent placeholder: the live child is nested under it and stays selectable", async () => {
    const onSelect = vi.fn();
    await mount(onSelect);
    const child = row("COM-001")!;
    expect(child).not.toBeNull();
    expect(child.getAttribute("style")).toContain("--tree-depth: 1");
    act(() => {
      child.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(onSelect).toHaveBeenCalledWith("COM-001");
  });
});
