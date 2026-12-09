// @vitest-environment jsdom
/**
 * @implements WID-047
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { InboxDetailsPanel } from "../InboxDetailsPanel";
import type { InboxItemDetails } from "../inboxDetails";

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

function render(item: InboxItemDetails | null, onClose: () => void) {
  act(() => {
    root.render(<InboxDetailsPanel item={item} onClose={onClose} />);
  });
}

describe("InboxDetailsPanel", () => {
  it("shows the catalog hint and no panel when no row is selected", () => {
    render(null, () => {});
    expect(container.querySelector(".inbox-details-panel")).toBeNull();
    expect(container.querySelector('[data-spec-id="WID-047"]')?.textContent).toBe(
      "Select an item in the list to see its details",
    );
  });

  it("renders kind, status, source link, full text and history for a selected row", () => {
    const onOpen = vi.fn();
    render(
      {
        id: "q-1",
        kind: "Question",
        status: "Waiting",
        source: { label: "run-2026-09-24T18:02", href: "/deliver/runs/run-1", onOpen },
        text: "Which retry backoff should the ingest worker use?",
        history: [
          { id: "h-1", when: "2026-09-24 18:00", actor: "analyst-1", summary: "Asked for clarification" },
        ],
      },
      () => {},
    );

    const panel = container.querySelector(".inbox-details-panel");
    expect(panel?.getAttribute("data-spec-id")).toBe("WID-047");
    expect(container.querySelector(".inbox-details-panel-kind")?.textContent).toBe("Question");
    expect(container.querySelector(".inbox-details-panel-status")?.textContent).toBe("Waiting");
    expect(container.querySelector(".inbox-details-panel-text")?.textContent).toBe(
      "Which retry backoff should the ingest worker use?",
    );

    const link = container.querySelector<HTMLAnchorElement>(".inbox-details-panel-source");
    expect(link?.textContent).toBe("run-2026-09-24T18:02");
    expect(link?.getAttribute("href")).toBe("/deliver/runs/run-1");
    const event = new MouseEvent("click", { bubbles: true, cancelable: true });
    act(() => {
      link?.dispatchEvent(event);
    });
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(event.defaultPrevented).toBe(true);

    const history = container.querySelectorAll(".inbox-details-panel-history-entry");
    expect(history).toHaveLength(1);
    expect(history[0].textContent).toContain("Asked for clarification");
  });

  it("renders the offered answer options (REQ-062)", () => {
    render(
      {
        id: "q-1",
        kind: "Question",
        status: "Waiting",
        text: "Which retry backoff should the ingest worker use?",
        options: ["Fixed 5s", "Exponential", "None"],
      },
      () => {},
    );
    const options = container.querySelectorAll(".inbox-details-panel-option");
    expect(Array.from(options).map((el) => el.textContent)).toEqual([
      "Fixed 5s",
      "Exponential",
      "None",
    ]);
  });

  it("renders no options list when the item has none", () => {
    render({ id: "q-1", kind: "Question", status: "Waiting", text: "…" }, () => {});
    expect(container.querySelector(".inbox-details-panel-options")).toBeNull();
  });

  it("renders the same actions the list row offers", () => {
    const onSelect = vi.fn();
    render(
      {
        id: "q-1",
        kind: "Question",
        status: "Waiting",
        text: "…",
        actions: [{ id: "answer", label: "Answer", onSelect }],
      },
      () => {},
    );
    const button = container.querySelector<HTMLButtonElement>(".inbox-details-panel-action");
    expect(button?.textContent).toBe("Answer");
    act(() => {
      button?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(onSelect).toHaveBeenCalledTimes(1);
  });

  it("calls onClose when the close button is clicked", () => {
    const onClose = vi.fn();
    render({ id: "q-1", kind: "Question", status: "Waiting", text: "…" }, onClose);
    const button = container.querySelector<HTMLButtonElement>(".inbox-details-panel-close");
    act(() => {
      button?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("calls onClose on Escape while a row is selected", () => {
    const onClose = vi.fn();
    render({ id: "q-1", kind: "Question", status: "Waiting", text: "…" }, onClose);
    act(() => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("does not attach an Escape handler when nothing is selected", () => {
    const onClose = vi.fn();
    render(null, onClose);
    act(() => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    });
    expect(onClose).not.toHaveBeenCalled();
  });

  it("moves focus to the close button when a row's details mount", () => {
    render({ id: "q-1", kind: "Question", status: "Waiting", text: "…" }, () => {});
    const button = container.querySelector(".inbox-details-panel-close");
    expect(document.activeElement).toBe(button);
  });
});
