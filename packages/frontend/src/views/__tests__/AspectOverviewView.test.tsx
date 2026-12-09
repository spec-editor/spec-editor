// @vitest-environment jsdom
/** @implements WID-081 */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { AspectOverviewView } from "../AspectOverviewView";
import { missingParts } from "@/graph/aspectHealth";
import { buildGraph } from "@/graph/model";
import type { ElementSummary } from "@/graph/types";

/** @implements WID-142 */
it("names all four missing parts and counts code-index bindings as code", () => {
  const elements = ["both", "code", "test", "none", "linked", "TC-1", "IMP-1"].map(id => ({
    id, title: id, aspect: id.includes("-1") ? "implementation" : "modules",
    element_type: "component", status: "confirmed", parent: null, children: [], derived_from: [], tags: [],
    relationships: id === "code" || id === "none" ? { tested_by: [{ role: "", target: "TC-1" }] }
      : id === "IMP-1" ? { implements: [{ role: "", target: "linked" }] } : {},
  })) as ElementSummary[];
  expect(Object.fromEntries(missingParts(elements, buildGraph(elements), new Set(["test", "none"])))).toEqual({
    both: "both", code: "code", test: "test", none: "none", linked: "test",
  });
});

const { client, load, reload } = vi.hoisted(() => ({ client: { callToolJson: vi.fn() }, load: vi.fn(), reload: vi.fn() }));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => client }));
vi.mock("@/mcp/elementList", () => ({ fetchElementList: load, reloadElementList: reload }));
const elements = [
  { id: "MOD-1", title: "Checkout", aspect: "modules", element_type: "requirement", status: "confirmed", relationships: {} },
  { id: "SRC-BUG-1", title: "Checkout bug", aspect: "sources", element_type: "bug", status: "open", relationships: { violates: [{ target: "MOD-1" }] } },
];

it("renders the bounded overview and follows a tree aspect selection", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  load.mockResolvedValue({ elements });
  client.callToolJson.mockResolvedValue({ aspects: [{ name: "modules", title: "Modules" }, { name: "sources", title: "Sources" }] });
  const container = document.createElement("div"), root = createRoot(container);
  document.body.append(container);
  const props = { selectedId: null, onSelect: vi.fn(), setViewMode: vi.fn(), window: "24h" };
  try {
    await act(async () => root.render(<AspectOverviewView {...props} />));
    expect(container.querySelector('[data-spec-id="WID-081"]')).not.toBeNull();
    expect(container.querySelectorAll('[data-testid="aspect-overview-node"]')).toHaveLength(2);
    const sources = [...container.querySelectorAll('[data-testid="aspect-overview-node"]')].find(node => node.textContent?.includes("Sources"))!;
    act(() => sources.dispatchEvent(new MouseEvent("click", { bubbles: true })));
    expect(props.onSelect).toHaveBeenCalledWith("sources");
    await act(async () => root.render(<AspectOverviewView {...props} selectedId="sources" />));
    expect(container.querySelector('[data-testid="aspect-overview-breadcrumbs"]')?.textContent).toBe("Sources");
    expect(container.querySelectorAll('[data-testid="aspect-overview-node"]')).toHaveLength(1);
    expect(load).toHaveBeenCalledTimes(1);
    // @implements WID-086 -- REQ-039: the overview shows the code/test figures,
    // so it requests metrics, once, through the shared lazy hook.
    expect(client.callToolJson.mock.calls.filter(([name]) => name === "run_metrics")).toHaveLength(1);
  } finally { act(() => root.unmount()); container.remove(); vi.unstubAllGlobals(); }
});
