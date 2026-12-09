// @vitest-environment jsdom
/**
 * @implements WID-045
 *
 * WID-045 AC-4: the Owner Inbox row offers exactly the actions of its kind.
 * The COM-176 selector is stubbed with one item of every kind; the actions
 * come from the shared COM-177 module (not stubbed), so the assertion covers
 * the real kind → actions derivation, with no extra buttons.
 *
 * WID-045 AC-5 / AC-6: the COM-177 client call (`McpClient.callToolJson`) is
 * stubbed to succeed / fail; on success the row turns answered/closed and
 * leaves the active list at once, on failure it keeps its kind and shows
 * the error.
 */
import { act } from "react";
import { RightDetailPanelProvider } from "@/layout/RightDetailPanel";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { OwnerInboxView } from "../OwnerInboxView";
import { ALL_INBOX_FILTER_KINDS } from "../inboxFilters";
import type { OwnerInboxSourceItem } from "@/shell/ownerInboxSelector";

const { stub, mcp } = vi.hoisted(() => ({
  stub: { items: [] as unknown[], refresh: (() => {}) as () => void },
  mcp: { callToolJson: vi.fn(), listTools: vi.fn() },
}));

vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));

vi.mock("@/shell/ownerInboxSelector", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/shell/ownerInboxSelector")>()),
  useOwnerInboxItems: () => ({ items: stub.items, activeCount: 4, teamCount: 0, teamItems: [], pending: false, refresh: stub.refresh }),
}));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const ITEMS: OwnerInboxSourceItem[] = [
  { id: "G-1", kind: "gate", audience: "owner", title: "gate item", text: "", status: "open", timestamp: "2026-09-26T10:05:00Z" },
  { id: "Q-1", kind: "question", title: "question item", text: "", status: "open", timestamp: "2026-09-26T10:04:00Z" },
  { id: "F-1", kind: "failed", title: "failed item", text: "", status: "failed", timestamp: "2026-09-26T10:03:00Z" },
  { id: "B-1", kind: "blocked", title: "blocked item", text: "", status: "blocked", timestamp: "2026-09-26T10:02:00Z" },
  { id: "A-1", kind: "answered_closed", title: "answered item", text: "", status: "answered", timestamp: "2026-09-26T10:01:00Z" },
];

const EXPECTED: Record<string, string[]> = {
  "gate item": ["Approve", "Reject"],
  "question item": ["Answer"],
  "failed item": ["Retry"],
  "blocked item": ["Refine"],
  "answered item": [],
};

let container: HTMLDivElement;
let root: Root | undefined;

beforeEach(() => {
  // The default filter hides answered/closed; enable every kind so that row
  // is rendered and its "no buttons" assertion is real.
  window.history.replaceState(null, "", `/?inboxKinds=${ALL_INBOX_FILTER_KINDS.join(",")}`);
  stub.items = ITEMS;
  stub.refresh = vi.fn();
  mcp.callToolJson.mockReset();
  mcp.callToolJson.mockResolvedValue({});
  mcp.listTools.mockResolvedValue([]);
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
});

describe("Owner Inbox row actions (WID-045 AC-4)", () => {
  it("offers exactly the actions of each kind: gate, question, failed, blocked, answered/closed", async () => {
    await act(async () => {
      root = createRoot(container);
      root.render(<RightDetailPanelProvider><OwnerInboxView selectedId={null} onSelect={() => {}} /></RightDetailPanelProvider>);
    });

    const rows = [...container.querySelectorAll<HTMLElement>(".owner-inbox-screen-row")];
    const byTitle = new Map(
      rows.map((r) => [
        r.querySelector(".owner-inbox-screen-row-title")?.textContent ?? "",
        [...r.querySelectorAll("button")].map((b) => b.textContent),
      ]),
    );
    expect([...byTitle.keys()].sort()).toEqual(Object.keys(EXPECTED).sort());
    for (const [title, buttons] of Object.entries(EXPECTED)) {
      expect(byTitle.get(title), title).toEqual(buttons);
    }
  });
  it("WID-045 AC-6: a failed action shows the error in the row, keeps its kind, and can be retried", async () => {
    mcp.callToolJson.mockRejectedValue(new Error("server unavailable"));
    await act(async () => {
      root = createRoot(container);
      root.render(<RightDetailPanelProvider><OwnerInboxView selectedId={null} onSelect={() => {}} /></RightDetailPanelProvider>);
    });
    const row = () =>
      [...container.querySelectorAll<HTMLElement>(".owner-inbox-screen-row")].find(
        (r) => r.querySelector(".owner-inbox-screen-row-title")?.textContent === "failed item",
      )!;
    const kindBefore = row().querySelector(".owner-inbox-screen-row-kind")?.textContent;
    const retry = () => [...row().querySelectorAll("button")].find((b) => b.textContent === "Retry")!;

    await act(async () => {
      retry().dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await act(async () => {
      await Promise.resolve();
    });

    expect(mcp.callToolJson).toHaveBeenCalledWith("answer_question", expect.objectContaining({ question_id: "F-1" }));
    expect(row()).toBeDefined();
    expect(row().querySelector(".owner-inbox-screen-row-error")?.textContent).toContain("server unavailable");
    expect(row().querySelector(".owner-inbox-screen-row-kind")?.textContent).toBe(kindBefore);
    expect(retry().disabled).toBe(false);
  });

  const rowTitled = (title: string) =>
    [...container.querySelectorAll<HTMLElement>(".owner-inbox-screen-row")].find(
      (r) => r.querySelector(".owner-inbox-screen-row-title")?.textContent === title,
    );
  const click = async (el: HTMLElement) => {
    await act(async () => {
      el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
  };

  it("WID-045 AC-5: a successful Answer moves the row out of the active list at once, without a reload", async () => {
    // Default filter: answered/closed rows are hidden, i.e. only the active part of the list is shown.
    window.history.replaceState(null, "", "/");
    await act(async () => {
      root = createRoot(container);
      root.render(<RightDetailPanelProvider><OwnerInboxView selectedId={null} onSelect={() => {}} /></RightDetailPanelProvider>);
    });
    const href = window.location.href;
    const row = rowTitled("question item")!;
    await click([...row.querySelectorAll("button")].find((b) => b.textContent === "Answer")!);

    const input = row.querySelector<HTMLInputElement>(".owner-inbox-screen-row-answer-input")!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, "go ahead");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await click([...row.querySelectorAll("button")].find((b) => b.textContent === "Send")!);

    expect(mcp.callToolJson).toHaveBeenCalledWith("answer_question", { question_id: "Q-1", answer: "go ahead" });
    // The stubbed COM-176 selector still reports the item as an open question
    // and its refresh() is a no-op, so the move is the row's own doing.
    expect(stub.refresh).toHaveBeenCalled();
    expect(rowTitled("question item")).toBeUndefined();
    expect(rowTitled("gate item")).toBeDefined();
    expect(window.location.href).toBe(href);
  });

  it("WID-045 AC-5: after a successful Retry the row shows as answered/closed with no actions", async () => {
    await act(async () => {
      root = createRoot(container);
      root.render(<RightDetailPanelProvider><OwnerInboxView selectedId={null} onSelect={() => {}} /></RightDetailPanelProvider>);
    });
    const row = () => rowTitled("failed item")!;
    await click([...row().querySelectorAll("button")].find((b) => b.textContent === "Retry")!);

    expect(mcp.callToolJson).toHaveBeenCalledWith("answer_question", { question_id: "F-1", answer: "retry" });
    expect(row().querySelector(".owner-inbox-screen-row-kind")?.textContent).toBe("Answered/closed");
    expect(row().querySelector(".owner-inbox-screen-row-kind-answered-closed")).not.toBeNull();
    expect(row().querySelectorAll("button")).toHaveLength(0);
    expect(row().querySelector(".owner-inbox-screen-row-error")).toBeNull();
  });

  const renderWith = async (items: unknown[], selectedId: string | null = null) => {
    stub.items = items;
    await act(async () => {
      root = createRoot(container);
      root.render(<RightDetailPanelProvider><OwnerInboxView selectedId={selectedId} onSelect={() => {}} /></RightDetailPanelProvider>);
    });
  };
  const btns = (r: HTMLElement) => [...r.querySelectorAll("button")].map((b) => b.textContent);
  const q = (over: Record<string, unknown>) => ({
    id: "Q-9", kind: "question", title: "opt", text: "", status: "open", timestamp: "2026-09-26T10:00:00Z", ...over,
  });

  it("CON-064/066: options give one chip each (raw token as data-tip), no text field; Other… only when free text allowed", async () => {
    await renderWith([q({ options: ["approve", "reject"] }), q({ id: "Q-10", title: "free", options: ["a"], freeTextAllowed: true })]);
    const plain = rowTitled("opt")!;
    expect(btns(plain)).toEqual(["Approve", "Reject"]);
    expect([...plain.querySelectorAll("button")].map((b) => b.getAttribute("data-tip"))).toEqual(["approve", "reject"]);
    expect(plain.querySelector("input")).toBeNull();
    const free = rowTitled("free")!;
    expect(btns(free)).toEqual(["A", "Other…"]);
    await click([...free.querySelectorAll("button")][1]);
    expect(free.querySelector(".owner-inbox-screen-row-answer-input")).not.toBeNull();
  });

  it("CON-066: empty options → Answer opens the free-text field, no Other… chip", async () => {
    await renderWith([q({ options: [], freeTextAllowed: true })]);
    const row = rowTitled("opt")!;
    expect(btns(row)).toEqual(["Answer"]);
    await click([...row.querySelectorAll("button")][0]);
    expect(row.querySelector(".owner-inbox-screen-row-answer-input")).not.toBeNull();
  });

  it("CON-067: out-of-range digits and keys typed in a text field are not shortcuts", async () => {
    await renderWith([q({ options: ["a", "b"] })], "Q-9");
    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "5", bubbles: true }));
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });
    const input = document.createElement("input");
    document.body.appendChild(input);
    await act(async () => {
      input.dispatchEvent(new KeyboardEvent("keydown", { key: "1", bubbles: true }));
    });
    input.remove();
    expect(mcp.callToolJson.mock.calls.filter((c) => c[0] === "answer_question")).toEqual([]);
  });

  it("CON-065: a destructive chip needs a second click and sends the raw token", async () => {
    await renderWith([q({ options: ["approve", "reject"] })]);
    const reject = () => [...rowTitled("opt")!.querySelectorAll("button")][1];
    await click(reject());
    expect(mcp.callToolJson.mock.calls.filter((c) => c[0] === "answer_question")).toEqual([]);
    expect(reject().textContent).toBe("Confirm reject");
    await click(reject());
    expect(mcp.callToolJson).toHaveBeenCalledWith("answer_question", { question_id: "Q-9", answer: "reject" });
  });

  it("CON-067: key 2 picks the second option; Enter answers a single option", async () => {
    const key = async (k: string) =>
      act(async () => {
        window.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true }));
      });
    await renderWith([q({ options: ["a", "b", "c"] })], "Q-9");
    await key("2");
    expect(mcp.callToolJson).toHaveBeenCalledWith("answer_question", { question_id: "Q-9", answer: "b" });
    act(() => root?.unmount());
    mcp.callToolJson.mockClear();
    await renderWith([q({ options: ["only"] })], "Q-9");
    await key("Enter");
    expect(mcp.callToolJson).toHaveBeenCalledWith("answer_question", { question_id: "Q-9", answer: "only" });
  });
});
