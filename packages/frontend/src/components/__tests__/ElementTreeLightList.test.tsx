// @vitest-environment jsdom
/**
 * The tree reads the light element list (`fields: "tree"`) — never the full
 * one with relationships — and, like the VS Code extension's
 * `specEditor.expandedAspects`, restores the aspect groups and nodes that
 * were open in the previous page load.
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
  { id: "MOD-001", aspect: "modules", element_type: "module", title: "Exporter", status: "draft", parent: null, children: ["COM-001"] },
  { id: "COM-001", aspect: "modules", element_type: "component", title: "CSV writer", status: "draft", parent: "MOD-001", children: [] },
  { id: "SRC-001", aspect: "source", element_type: "requirement", title: "Export to CSV", status: "draft", parent: null, children: [] },
];

let container: HTMLDivElement;
let root: Root | undefined;

async function mountTree(props: { focusAspect?: string | null } = {}) {
  await act(async () => {
    root = createRoot(container);
    root.render(<ElementTree {...props} />);
  });
  // A fixed number of microtask flushes is not enough under the full suite's
  // load (REQ-101): wait until the list has actually rendered its rows.
  await vi.waitFor(async () => {
    await act(async () => {
      await Promise.resolve();
    });
    expect(container.querySelector("[data-element-id]")).not.toBeNull();
  });
}

function unmountTree() {
  act(() => root?.unmount());
  root = undefined;
}

const row = (id: string) => container.querySelector(`[data-element-id="${id}"]`);

function click(el: Element | null) {
  act(() => {
    el!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  });
}

beforeEach(() => {
  invalidateElementList();
  window.localStorage.clear();
  window.history.replaceState(null, "", "/");
  HTMLElement.prototype.scrollIntoView = vi.fn();
  callToolJson.mockReset();
  callToolJson.mockImplementation(async () => ({ elements: ELEMENTS, unlinked_count: 0, suspect_count: 0 }));
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  unmountTree();
  container.remove();
});

describe("ElementTree — light list", () => {
  it("asks list_all_elements for the tree fields only, once", async () => {
    await mountTree();
    const listCalls = callToolJson.mock.calls.filter(([tool]) => tool === "list_all_elements");
    expect(listCalls).toEqual([["list_all_elements", { fields: "tree" }, { coalesce: false }]]);
  });
});

describe("ElementTree — expanded state across page loads", () => {
  it("restores the aspect groups and nodes saved by a previous load", async () => {
    // First page load: the first aspect opens by default; the owner opens
    // the second aspect and expands MOD-001.
    await mountTree();
    expect(row("MOD-001")).not.toBeNull();
    expect(row("COM-001")).toBeNull();
    expect(row("SRC-001")).toBeNull();
    click(container.querySelector('[data-aspect-header="source"] .aspect-chevron'));
    click(container.querySelector('[data-testid="tree-node-toggle-MOD-001"]'));
    expect(row("COM-001")).not.toBeNull();
    expect(JSON.parse(window.localStorage.getItem(TREE_EXPANDED_NODES_STORAGE_KEY)!)).toEqual(["MOD-001"]);
    expect(JSON.parse(window.localStorage.getItem(TREE_EXPANDED_ASPECTS_STORAGE_KEY)!).sort()).toEqual([
      "modules",
      "source",
    ]);
    unmountTree();

    // Next page load (fresh list fetch): both groups and the node come back open.
    invalidateElementList();
    await mountTree();
    expect(row("MOD-001")).not.toBeNull();
    expect(row("COM-001")).not.toBeNull();
    expect(row("SRC-001")).not.toBeNull();
  });

  it("the page's initial aspect does not collapse the restored groups", async () => {
    window.localStorage.setItem(TREE_EXPANDED_ASPECTS_STORAGE_KEY, JSON.stringify(["source"]));
    window.localStorage.setItem(TREE_EXPANDED_NODES_STORAGE_KEY, JSON.stringify(["MOD-001"]));
    await mountTree({ focusAspect: "modules" });
    expect(row("SRC-001")).not.toBeNull();
    expect(row("COM-001")).not.toBeNull();
  });
});
