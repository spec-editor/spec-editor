// @vitest-environment jsdom
/**
 * @implements WID-046
 *
 * Integration coverage for WID-046 through the real `OwnerInboxScreen`: the
 * filter bar, `filterInboxRows`, and `useInboxFilterUrlState` are exercised
 * together (not mocked), including a simulated page reload — unmount the
 * screen, capture the URL the filters were written to, then remount fresh so
 * the screen hydrates its filter state from that URL exactly like an actual
 * refresh would.
 */
import { act } from "react";
import { RightDetailPanelProvider } from "@/layout/RightDetailPanel";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { OwnerInboxScreen, type OwnerInboxItem } from "../OwnerInboxScreen";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const ITEMS: OwnerInboxItem[] = [
  { id: "q-1", kind: "Question", status: "Waiting", text: "…", title: "Q1", filterKind: "question", sourceKind: "run" },
  { id: "g-1", kind: "Gate", status: "Waiting", text: "…", title: "G1", filterKind: "gate", sourceKind: "agent" },
  {
    id: "b-1",
    kind: "Blocked",
    status: "Waiting",
    text: "…",
    title: "B1",
    filterKind: "blocked",
    sourceKind: "delivery-element",
  },
  { id: "a-1", kind: "Answered", status: "Closed", text: "…", title: "A1", filterKind: "answered-closed", sourceKind: "agent" },
];

let container: HTMLDivElement;
let root: Root;

function mount(items: OwnerInboxItem[]) {
  act(() => {
    root.render(<RightDetailPanelProvider><OwnerInboxScreen items={items} /></RightDetailPanelProvider>);
  });
}

function checkboxFor(label: string): HTMLInputElement {
  const box = [...container.querySelectorAll<HTMLInputElement>("input[type=checkbox]")].find(
    (cb) => cb.closest("label")?.textContent === label,
  );
  if (!box) throw new Error(`no checkbox found for label "${label}"`);
  return box;
}

function click(el: HTMLInputElement) {
  act(() => {
    el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  });
}

function visibleRowIds(): string[] {
  return [...container.querySelectorAll(".owner-inbox-screen-row")].map((row) =>
    row.querySelector(".owner-inbox-screen-row-title")!.textContent!,
  );
}

beforeEach(() => {
  window.history.replaceState(null, "", "/");
  container = document.createElement("div");
  document.body.appendChild(container);
  act(() => {
    root = createRoot(container);
  });
});

afterEach(() => {
  act(() => {
    root.unmount();
  });
  container.remove();
});

describe("OwnerInboxScreen filters (WID-046 integration)", () => {
  it("hides answered-closed rows by default and shows the visible/total counter", () => {
    mount(ITEMS);
    expect(visibleRowIds()).toEqual(["Q1", "G1", "B1"]);
    expect(container.querySelector(".inbox-filter-bar-count")?.textContent).toBe("3 of 4");
  });

  it("combines kind and source filters with AND, updating the list without navigating", () => {
    mount(ITEMS);
    const before = window.history.length;

    click(checkboxFor("Question"));
    click(checkboxFor("Blocked"));
    click(checkboxFor("Agent"));

    expect(visibleRowIds()).toEqual(["G1"]);
    expect(container.querySelector(".inbox-filter-bar-count")?.textContent).toBe("1 of 4");
    expect(window.history.length).toBe(before);
  });

  it("restores the same filter selection and filtered row set after a page reload", () => {
    mount(ITEMS);
    click(checkboxFor("Question"));
    click(checkboxFor("Blocked"));
    click(checkboxFor("Agent"));
    expect(visibleRowIds()).toEqual(["G1"]);

    const reloadedSearch = window.location.search;
    expect(reloadedSearch).toContain("inboxKinds=gate%2Cfailed");
    expect(reloadedSearch).toContain("inboxSources=agent");

    act(() => {
      root.unmount();
    });
    container.remove();
    container = document.createElement("div");
    document.body.appendChild(container);
    act(() => {
      root = createRoot(container);
    });

    mount(ITEMS);

    expect(checkboxFor("Question").checked).toBe(false);
    expect(checkboxFor("Gate").checked).toBe(true);
    expect(checkboxFor("Blocked").checked).toBe(false);
    expect(checkboxFor("Agent").checked).toBe(true);
    expect(visibleRowIds()).toEqual(["G1"]);
    expect(container.querySelector(".inbox-filter-bar-count")?.textContent).toBe("1 of 4");
  });
});
