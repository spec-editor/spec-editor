// @vitest-environment jsdom
/** @implements COM-1867 — render_interaction_layout: the hint is only an empty state, shown when no scenario is chosen. */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { InteractionView } from "../InteractionView";

const { mcp, elements } = vi.hoisted(() => ({
  mcp: { callToolJson: vi.fn(), listTools: vi.fn() },
  elements: { list: [] as unknown[] },
}));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/elementList", () => ({ fetchElementList: async () => ({ elements: elements.list }) }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: ReturnType<typeof createRoot> | undefined;
let container: HTMLDivElement;
afterEach(async () => {
  if (root) await act(async () => root!.unmount());
  root = undefined;
  container?.remove();
  window.localStorage.clear();
  window.history.replaceState({}, "", "/");
});

const render = async (selectedId: string | null) => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root!.render(<InteractionView selectedId={selectedId} onSelect={() => {}} window="" setViewMode={() => {}} />));
};
const hint = () => container.querySelector('[data-testid="interaction-empty-hint"]');

it("shows the hint as the empty state when no scenario is chosen", async () => {
  elements.list = [];
  await render(null);
  expect(hint()?.textContent).toBe("Interaction draws this scenario's steps; select a step to see its element");
  expect(hint()?.getAttribute("data-spec-id")).toBe("CON-030");
});

it("drops the hint once a scenario is chosen in the tree", async () => {
  elements.list = [{ id: "DSC-020", title: "Scenario", aspect: "user_scenarios", element_type: "scenario", children: [] }];
  await render("DSC-020");
  expect(hint()).toBeNull();
  expect(container.querySelector('[data-testid="interaction-no-steps-link"]')?.textContent).toBe("DSC-020");
});
