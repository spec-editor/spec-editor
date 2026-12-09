// @vitest-environment jsdom
/** @implements WID-097 @implements CON-030 */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { InteractionView } from "../InteractionView";
import type { ViewComponentProps } from "@/shell/types";

const { client } = vi.hoisted(() => ({ client: { callToolJson: vi.fn() } }));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => client }));
vi.mock("@/mcp/elementList", () => ({ fetchElementList: () => client.callToolJson("list_all_elements") }));

it("shows the tree-selected scenario and updates its value without adding a dropdown", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  window.history.replaceState(null, "", "/?time=design&media=dynamic&element=DSC-1");
  window.localStorage.clear();
  client.callToolJson.mockResolvedValue({ elements: [
    { id: "DSC-1", title: "First scenario", aspect: "user_scenarios", element_type: "scenario" },
    { id: "DSC-2", title: "Second scenario", aspect: "user_scenarios", element_type: "scenario" },
  ] });
  const container = document.createElement("div"), root = createRoot(container);
  document.body.append(container);
  const props = { selectedId: "DSC-1", onSelect: vi.fn(), setViewMode: vi.fn(), window: "24h" } satisfies ViewComponentProps;
  try {
    await act(async () => root.render(<InteractionView {...props} />));
    const field = () => container.querySelector<HTMLInputElement>('[data-testid="interaction-scenario"]')!;
    expect(field().value).toBe("First scenario DSC-1");
    expect(field().readOnly).toBe(true);
    expect(field().title).toBe("First scenario");
    expect(container.querySelector('select[data-testid="interaction-scenario"]')).toBeNull();
    await act(async () => root.render(<InteractionView {...props} selectedId="DSC-2" />));
    expect(field().value).toBe("Second scenario DSC-2");
    expect(container.querySelector('[data-testid="interaction-no-steps"]')?.textContent).toContain("DSC-2");
    expect(window.localStorage.getItem("interaction.lastScenario")).toBe("DSC-2");
  } finally {
    act(() => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
  }
});
