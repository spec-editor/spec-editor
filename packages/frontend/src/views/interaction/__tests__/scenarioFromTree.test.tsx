// @vitest-environment jsdom
/** @implements COM-1870 — the scenario shown is the one selected in the left tree; no scenario dropdown, search stays. */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { InteractionView } from "../InteractionView";

const { mcp } = vi.hoisted(() => ({ mcp: { callToolJson: vi.fn(), listTools: vi.fn() } }));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/elementList", () => ({
  fetchElementList: async () => ({
    elements: [
      { id: "DSC-001", title: "First", aspect: "user_scenarios", element_type: "scenario", children: [] },
      { id: "DSC-002", title: "Second", aspect: "user_scenarios", element_type: "scenario", children: [] },
    ],
  }),
}));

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

const render = (selectedId: string | null) =>
  act(async () => root!.render(<InteractionView selectedId={selectedId} onSelect={() => {}} window="" setViewMode={() => {}} />));

it("shows the scenario selected in the tree, with no scenario dropdown and the search kept", async () => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await render("DSC-001");
  const shown = () => container.querySelector('[data-testid="interaction-no-steps-link"]')?.textContent;
  expect(shown()).toBe("DSC-001");
  await render("DSC-002");
  expect(shown()).toBe("DSC-002");
  const scenario = container.querySelector<HTMLInputElement>('input[data-testid="interaction-scenario"]');
  expect(scenario?.value).toBe("Second DSC-002");
  expect(scenario?.readOnly).toBe(true);
  expect(container.querySelector('select[data-testid="interaction-scenario"]')).toBeNull();
  expect(container.querySelector('[data-testid="interaction-lane-filter"]')).not.toBeNull();
});
