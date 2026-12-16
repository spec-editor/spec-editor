// @vitest-environment jsdom
/**
 * @implements screen-owner-inbox
 */
import { act } from "react";
import { RightDetailPanelProvider } from "@/layout/RightDetailPanel";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { OwnerInboxScreen, type OwnerInboxItem } from "../OwnerInboxScreen";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;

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
});

function render(items: OwnerInboxItem[]) {
  act(() => {
    root.render(<RightDetailPanelProvider><OwnerInboxScreen items={items} /></RightDetailPanelProvider>);
  });
}

describe("OwnerInboxScreen", () => {
  /** @implements COM-2575 — resolve_row_element_column */
  it("shows the element ids the question context names, and a dash only when it names none", () => {
    render([
      { id: "q-1", kind: "Question", status: "Waiting", text: "Why parked?", elementIds: ["COM-1"] },
      { id: "q-2", kind: "Question", status: "Waiting", text: "Which ones?", elementIds: ["COM-2", "COM-3"] },
      { id: "q-3", kind: "Question", status: "Waiting", text: "No element" },
    ]);
    const cells = [...container.querySelectorAll('[data-testid="inbox-row-element"]')];
    expect(cells[0].textContent).toBe("COM-1");
    expect(cells[1].textContent).toBe("COM-2COM-3");
    expect(cells[2].textContent).toBe("—");
  });

  it("shows the explicit empty state instead of a blank list", () => {
    render([]);
    expect(container.querySelector(".owner-inbox-screen-empty")?.textContent).toBe(
      "Nothing is waiting for your decision",
    );
  });

  it("lays out the list on the left and the details panel on the right, with nothing selected initially", () => {
    const items: OwnerInboxItem[] = [
      { id: "q-1", kind: "Question", status: "Waiting", text: "…" },
      { id: "q-2", kind: "Gate", status: "Waiting", text: "…" },
    ];
    render(items);
    const list = container.querySelector(".owner-inbox-screen-list");
    expect(list).not.toBeNull();
    expect(container.querySelector(".inbox-details-panel")).toBeNull();
    expect(container.querySelectorAll(".owner-inbox-screen-row")).toHaveLength(2);
    expect(container.querySelector(".owner-inbox-screen-row-selected")).toBeNull();
  });

  it("moves the row highlight with ArrowDown/ArrowUp without opening the panel", () => {
    const items: OwnerInboxItem[] = [
      { id: "q-1", kind: "Question", status: "Waiting", text: "…" },
      { id: "q-2", kind: "Gate", status: "Waiting", text: "…" },
    ];
    render(items);
    const list = container.querySelector(".owner-inbox-screen-list") as HTMLDivElement;

    act(() => {
      list.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true, cancelable: true }));
    });
    expect(container.querySelector(".owner-inbox-screen-row-selected")?.textContent).toContain("Question");
    expect(container.querySelector(".inbox-details-panel-kind")).toBeNull();
  });

  it("opens the panel on Enter and keeps it in sync as the highlight moves", () => {
    const items: OwnerInboxItem[] = [
      { id: "q-1", kind: "Question", status: "Waiting", text: "…" },
      { id: "q-2", kind: "Gate", status: "Waiting", text: "…" },
    ];
    render(items);
    const list = container.querySelector(".owner-inbox-screen-list") as HTMLDivElement;

    act(() => {
      list.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
    });
    expect(container.querySelector(".inbox-details-panel-kind")?.textContent).toBe("Question");

    act(() => {
      list.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true, cancelable: true }));
    });
    expect(container.querySelector(".inbox-details-panel-kind")?.textContent).toBe("Gate");
    expect(container.querySelector(".owner-inbox-screen-row-selected")?.textContent).toContain("Gate");
  });

  it("selects a row on click and opens the details panel", () => {
    const items: OwnerInboxItem[] = [
      { id: "q-1", kind: "Question", status: "Waiting", text: "…" },
      { id: "q-2", kind: "Gate", status: "Waiting", text: "…" },
    ];
    render(items);
    const rows = container.querySelectorAll(".owner-inbox-screen-row");
    act(() => {
      rows[1].dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(container.querySelector(".inbox-details-panel-kind")?.textContent).toBe("Gate");
    expect(container.querySelector(".owner-inbox-screen-row-selected")?.textContent).toContain("Gate");
  });

  it("closing the panel (Esc or close button) preserves the list selection and returns focus to the list", () => {
    const items: OwnerInboxItem[] = [
      { id: "q-1", kind: "Question", status: "Waiting", text: "…" },
      { id: "q-2", kind: "Gate", status: "Waiting", text: "…" },
    ];
    render(items);
    const rows = container.querySelectorAll(".owner-inbox-screen-row");
    act(() => {
      rows[1].dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(container.querySelector(".inbox-details-panel-kind")?.textContent).toBe("Gate");

    act(() => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    });

    expect(container.querySelector(".inbox-details-panel")).toBeNull();
    expect(container.querySelector(".owner-inbox-screen-row-selected")?.textContent).toContain("Gate");
    expect(document.activeElement).toBe(container.querySelector(".owner-inbox-screen-list"));
  });

  it("moves actions, input and errors into the shell panel once, and restores them on close", () => {
    const onApprove = vi.fn();
    const items: OwnerInboxItem[] = [
      {
        id: "q-1",
        kind: "Gate",
        status: "Waiting",
        text: "…",
        actions: [{ id: "approve", label: "Approve", onSelect: onApprove }],
        actionForm: <input aria-label="Decision reason" />,
        actionError: "The previous request failed",
      },
    ];
    render(items);

    const rowAction = container.querySelector<HTMLButtonElement>(".owner-inbox-screen-row-action");
    expect(rowAction?.textContent).toBe("Approve");

    act(() => {
      container
        .querySelector(".owner-inbox-screen-row")
        ?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(container.querySelector(".inbox-details-panel-action")?.textContent).toBe("Approve");
    const screen = container.querySelector(".owner-inbox-screen")!;
    const panel = container.querySelector(".panel-right")!;
    expect(screen.contains(panel)).toBe(false);
    expect(screen.querySelectorAll(".owner-inbox-screen-row button,.owner-inbox-screen-row input,.owner-inbox-screen-row [role=alert]")).toHaveLength(0);
    expect(panel.querySelectorAll("input")).toHaveLength(1);
    expect(panel.querySelector("[role=alert]")?.textContent).toContain("The previous request failed");
    act(() => (panel.querySelector(".inbox-details-panel-action") as HTMLButtonElement).click());
    expect(onApprove).toHaveBeenCalledTimes(1);
    act(() => (panel.querySelector(".inbox-details-panel-close") as HTMLButtonElement).click());
    expect(container.querySelector(".panel-right")).toBeNull();
    expect(screen.querySelectorAll(".owner-inbox-screen-row button,.owner-inbox-screen-row input,.owner-inbox-screen-row [role=alert]")).toHaveLength(3);
  });

  it("does not select the row when clicking one of its actions", () => {
    const onApprove = vi.fn();
    const items: OwnerInboxItem[] = [
      {
        id: "q-1",
        kind: "Gate",
        status: "Waiting",
        text: "…",
        actions: [{ id: "approve", label: "Approve", onSelect: onApprove }],
      },
    ];
    render(items);

    const rowAction = container.querySelector<HTMLButtonElement>(".owner-inbox-screen-row-action");
    act(() => {
      rowAction?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });

    expect(onApprove).toHaveBeenCalledTimes(1);
    expect(container.querySelector(".owner-inbox-screen-row-selected")).toBeNull();
    expect(container.querySelector(".inbox-details-panel")).toBeNull();
  });

  /** @implements WID-164 */
  describe("phone-width single-column layout (WID-164)", () => {
    const originalMatchMedia = window.matchMedia;

    function mockPhoneViewport(matches: boolean) {
      window.matchMedia = vi.fn((query: string) => ({
        matches: query === "(max-width: 650px)" ? matches : false,
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })) as unknown as typeof window.matchMedia;
    }

    afterEach(() => {
      window.matchMedia = originalMatchMedia;
    });

    it("renders single-column list and detail with evidence links and desktop choices without RightDetailPanel", () => {
      mockPhoneViewport(true);
      const onRetry = vi.fn();
      const onOpenElement = vi.fn();
      const items: OwnerInboxItem[] = [
        {
          id: "Q-1",
          kind: "Question",
          filterKind: "question",
          status: "open",
          title: "Retry checkout on MOD-1",
          text: "Should checkout in MOD-1 retry once on timeout (see SRC-1)?",
          elementIds: ["MOD-1", "SRC-1"],
          actions: [
            { id: "discuss", label: "Discuss", onSelect: vi.fn() },
            { id: "option:accept", label: "Accept as is", onSelect: vi.fn() },
            { id: "option:retry", label: "Retry analysis", onSelect: onRetry },
          ],
        },
        {
          id: "Q-2",
          kind: "Question",
          filterKind: "question",
          status: "open",
          title: "Keep refund cap",
          text: "Keep refund cap?",
        },
      ];
      act(() => {
        root.render(
          <RightDetailPanelProvider>
            <OwnerInboxScreen
              items={items}
              onOpenElement={onOpenElement}
              resolveId={(id) => (id === "MOD-1" || id === "SRC-1" ? () => onOpenElement(id) : null)}
            />
          </RightDetailPanelProvider>,
        );
      });

      expect(container.querySelector('[data-spec-id="WID-164"]')).not.toBeNull();
      expect(container.querySelector(".owner-inbox-screen-list")).not.toBeNull();
      expect(container.querySelector(".panel-right")).toBeNull();
      expect(container.querySelector('[data-testid="phone-inbox-detail"]')).toBeNull();

      // Open Q-1 into single-column detail view: list unmounts, no RightDetailPanel portal.
      act(() => {
        container.querySelector(".owner-inbox-screen-row")?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });

      expect(container.querySelector(".panel-right")).toBeNull();
      expect(container.querySelector(".owner-inbox-screen-list")).toBeNull();
      const detail = container.querySelector('[data-testid="phone-inbox-detail"]')!;
      expect(detail).not.toBeNull();
      expect(detail.textContent).toContain("Should checkout in MOD-1 retry once on timeout (see SRC-1)?");

      // Evidence links (WID-110 ElementTicker + element link) and desktop choices are present.
      const tickers = [...detail.querySelectorAll<HTMLElement>('[data-testid="element-link"]')];
      expect(tickers.map((el) => el.textContent)).toEqual(["MOD-1", "SRC-1"]);
      expect(detail.querySelector(".inbox-details-panel-element")?.textContent).toBe("MOD-1");

      const actionLabels = [...detail.querySelectorAll<HTMLButtonElement>(".inbox-details-panel-action")].map(
        (b) => b.textContent,
      );
      expect(actionLabels).toEqual(["Discuss", "Accept as is", "Retry analysis"]);

      // Back button returns to the single-column list, keeping highlight and focus.
      act(() => {
        detail.querySelector<HTMLButtonElement>('[data-testid="phone-inbox-back"]')?.click();
      });
      expect(container.querySelector('[data-testid="phone-inbox-detail"]')).toBeNull();
      expect(container.querySelector(".owner-inbox-screen-list")).not.toBeNull();
      expect(container.querySelector(".owner-inbox-screen-row-selected")?.textContent).toContain("Q-1");
      expect(document.activeElement).toBe(container.querySelector(".owner-inbox-screen-list"));

      // Reopen Q-1, invoke answer choice, and transition Q-1 to answered-closed -> returns to open list.
      act(() => {
        container.querySelector(".owner-inbox-screen-row")?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });
      act(() => {
        const retryBtn = [...container.querySelectorAll<HTMLButtonElement>(".inbox-details-panel-action")].find(
          (b) => b.textContent === "Retry analysis",
        );
        retryBtn?.click();
      });
      expect(onRetry).toHaveBeenCalledTimes(1);

      const updatedItems: OwnerInboxItem[] = [
        { ...items[0], kind: "Answered/closed", filterKind: "answered-closed", status: "answered" },
        items[1],
      ];
      act(() => {
        root.render(
          <RightDetailPanelProvider>
            <OwnerInboxScreen items={updatedItems} />
          </RightDetailPanelProvider>,
        );
      });
      expect(container.querySelector('[data-testid="phone-inbox-detail"]')).toBeNull();
      const remainingRows = [...container.querySelectorAll(".owner-inbox-screen-row")];
      expect(remainingRows).toHaveLength(1);
      expect(remainingRows[0].textContent).toContain("Q-2");
    });
  });
});
