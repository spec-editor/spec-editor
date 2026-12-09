// @vitest-environment jsdom
/**
 * @implements WID-046
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { createDefaultInboxFilterState, type InboxFilterState } from "../inboxFilters";
import { InboxFilterBar } from "../InboxFilterBar";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;
let latestFilters: InboxFilterState | null = null;

function Host({ initial }: { initial: InboxFilterState }) {
  latestFilters = initial;
  return (
    <InboxFilterBar
      filters={initial}
      onChange={(next) => {
        latestFilters = next;
        render(next);
      }}
      availableSources={["run", "agent"]}
      visibleCount={3}
      totalCount={5}
    />
  );
}

function render(state: InboxFilterState) {
  act(() => {
    root.render(<Host initial={state} />);
  });
}

beforeEach(() => {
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
  latestFilters = null;
});

describe("InboxFilterBar", () => {
  it("has a handled filter and no team chip", () => {
    render(createDefaultInboxFilterState());
    expect(container.querySelector('[data-testid="inbox-team-filter"]')).toBeNull();
    const handled = container.querySelector<HTMLInputElement>('[data-testid="inbox-show-handled"] input')!;
    act(() => handled.click());
    expect(latestFilters?.handled).toBe(true);
  });

  it("carries the WID-046 spec id on its root element", () => {
    render(createDefaultInboxFilterState());
    const bar = container.querySelector(".inbox-filter-bar");
    expect(bar?.getAttribute("data-spec-id")).toBe("WID-046");
  });

  it("renders a checkbox per kind, checked according to the current filter state", () => {
    render(createDefaultInboxFilterState());
    const checkboxes = container.querySelectorAll<HTMLInputElement>(
      ".inbox-filter-bar-group:first-of-type input[type=checkbox]",
    );
    expect(checkboxes).toHaveLength(5);
    const checkedLabels = [...checkboxes]
      .filter((cb) => cb.checked)
      .map((cb) => cb.closest("label")?.textContent);
    expect(checkedLabels).not.toContain("Answered/closed");
  });

  it("only offers the given available sources", () => {
    render(createDefaultInboxFilterState());
    const groups = container.querySelectorAll(".inbox-filter-bar-group");
    const sourceGroup = groups[1];
    expect(sourceGroup.querySelectorAll("input[type=checkbox]")).toHaveLength(2);
  });

  it("hides the source group entirely when no sources are available", () => {
    act(() => {
      root.render(
        <InboxFilterBar
          filters={createDefaultInboxFilterState()}
          onChange={() => {}}
          availableSources={[]}
          visibleCount={0}
          totalCount={0}
        />,
      );
    });
    expect(container.querySelectorAll(".inbox-filter-bar-group")).toHaveLength(1);
  });

  it("toggles a kind on and off via checkbox click, reporting the next state through onChange", () => {
    render(createDefaultInboxFilterState());
    const gateCheckbox = [...container.querySelectorAll<HTMLInputElement>("input[type=checkbox]")].find(
      (cb) => cb.closest("label")?.textContent === "Gate",
    )!;
    act(() => {
      gateCheckbox.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(latestFilters?.kinds).not.toContain("gate");
  });

  it("toggles a source on via checkbox click", () => {
    render(createDefaultInboxFilterState());
    const runCheckbox = [...container.querySelectorAll<HTMLInputElement>("input[type=checkbox]")].find(
      (cb) => cb.closest("label")?.textContent === "Run",
    )!;
    act(() => {
      runCheckbox.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(latestFilters?.sources).toContain("run");
  });

  it("shows the visible/total row counter", () => {
    render(createDefaultInboxFilterState());
    expect(container.querySelector(".inbox-filter-bar-count")?.textContent).toBe("3 of 5");
  });

  it("resets to the default filter state via the reset button", () => {
    render({ kinds: ["gate"], sources: ["run"], query: "", handled: false, team: false });
    const resetButton = container.querySelector<HTMLButtonElement>(".inbox-filter-bar-reset")!;
    act(() => {
      resetButton.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(latestFilters).toEqual(createDefaultInboxFilterState());
  });
});
