// @vitest-environment jsdom
/** @implements COM-1871 — the Interaction view has Fit-to-window and 100 % buttons, as on Graph. */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { InteractionView } from "../InteractionView";

const { mcp } = vi.hoisted(() => ({ mcp: { callToolJson: vi.fn(), listTools: vi.fn() } }));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/elementList", () => ({
  fetchElementList: async () => ({
    elements: [{ id: "DSC-001", title: "First", aspect: "user_scenarios", element_type: "scenario", children: [] }],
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

it("renders Fit and 100 % buttons and they can be clicked without error", async () => {
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  const errors = vi.spyOn(console, "error").mockImplementation(() => {});
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () =>
    root!.render(<InteractionView selectedId="DSC-001" onSelect={() => {}} window="" setViewMode={() => {}} />),
  );
  const fit = container.querySelector<HTMLButtonElement>('[data-testid="interaction-fit"]');
  const actual = container.querySelector<HTMLButtonElement>('[data-testid="interaction-actual"]');
  expect(fit?.textContent).toBe("Fit");
  expect(actual?.textContent).toBe("100 %");
  await act(async () => fit!.click());
  await act(async () => actual!.click());
  expect(errors).not.toHaveBeenCalled();
  errors.mockRestore();
});
