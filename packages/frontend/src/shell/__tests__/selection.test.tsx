// @vitest-environment jsdom
/** @implements STE-060 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it } from "vitest";
import { useSelection, type UseSelectionResult } from "../selection";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let selection: UseSelectionResult;
let root: Root;
let container: HTMLDivElement;

function Selection() {
  selection = useSelection();
  return <div>{selection.selectedId}</div>;
}

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => root.render(<Selection />));
  act(() => {
    selection.selectElement(null);
    selection.setViewMode("inbox");
  });
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

it.each(["Q-3662", "Q-NONNUMERIC"])("rejects %s without replacing an element when switching views", (id) => {
  act(() => selection.selectElement("MOD-1"));
  act(() => selection.selectElement(id));
  expect(selection.selectedId).toBe("MOD-1");
  act(() => selection.navigateTo(id, "diagram"));
  expect(selection.selectedId).toBe("MOD-1");
  expect(selection.viewMode).toBe("diagram");
});

it("allows a missing element address to reach the not-found state and supports clearing it", () => {
  act(() => selection.navigateTo("MOD-MISSING", "diagram"));
  expect(selection.selectedId).toBe("MOD-MISSING");
  act(() => selection.selectElement(null));
  expect(selection.selectedId).toBeNull();
});
