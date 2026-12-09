// @vitest-environment jsdom
/**
 * @implements WID-044
 * @implements WID-045
 *
 * The Owner Inbox screen as it is actually wired: rows come from the shared
 * COM-176 selector, each row's actions come from the shared COM-177 actions
 * module and are decided by the row's kind, a successful action re-reads the
 * selector (so the answered row leaves the active part of the list with no
 * page reload), and a failed action shows its error ON the row without
 * removing it.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { OwnerInboxView } from "../OwnerInboxView";
import { resetOwnerInboxSnapshot } from "@/shell/ownerInboxSelector";
import { registerSection } from "@/shell/registry";
import { useSelection } from "@/shell/selection";

const { callToolJson, mcp } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mcp: { callToolJson, listTools: vi.fn().mockResolvedValue([]) } };
});

vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

/** jsdom has no EventSource; the selector's live-update subscription only needs one that never fires. */
vi.stubGlobal(
  "EventSource",
  class {
    addEventListener() {}
    removeEventListener() {}
    close() {}
  },
);

let container: HTMLDivElement;
let root: Root | undefined;

/** One open question, answerable — the only kind the open-source core has a
 * source for; the other kinds arrive through `registerOwnerInboxSource`. */
let questions: Array<{ id: string; agent: string; question: string; status: string; timestamp: string }>;

function mockServer(answer: (id: string, text: string) => void) {
  callToolJson.mockImplementation(async (tool: string, args: Record<string, unknown>) => {
    if (tool === "inbox") return { open_count: questions.length, questions };
    if (tool === "answer_question") {
      answer(String(args.question_id), String(args.answer));
      return { status: "ok" };
    }
    throw new Error(`unexpected tool ${tool}`);
  });
}

async function mount() {
  await act(async () => {
    root = createRoot(container);
    root.render(<OwnerInboxView selectedId={null} onSelect={() => {}} />);
  });
  await act(async () => {
    await Promise.resolve();
  });
}

function rows(): HTMLElement[] {
  return [...container.querySelectorAll<HTMLElement>(".owner-inbox-screen-row")];
}

function actionButtons(row: HTMLElement): HTMLButtonElement[] {
  return [...row.querySelectorAll<HTMLButtonElement>(".owner-inbox-screen-row-action")];
}

function click(button: HTMLButtonElement) {
  act(() => button.dispatchEvent(new MouseEvent("click", { bubbles: true })));
}

async function type(input: HTMLInputElement, value: string) {
  const setValue = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")!.set!;
  await act(async () => {
    setValue.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

beforeEach(() => {
  questions = [
    { id: "Q-1", agent: "analyst", question: "Which option?", status: "open", timestamp: "2026-09-26T10:00:00Z" },
  ];
  // Each test is its own page load: no shared snapshot from the last one.
  resetOwnerInboxSnapshot();
  callToolJson.mockReset();
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
});

describe("OwnerInboxView", () => {
  /** @implements COM-1828 */
  it("links the Inbox to the Ops feed once the Ops section is registered", async () => {
    mockServer(() => {});
    await mount();
    expect(container.querySelector('[data-testid="inbox-ops-feed-link"]')).toBeNull();

    act(() => root?.unmount());
    registerSection({ id: "ops", label: "Ops", order: 30, views: [{ id: "ops-feed", label: "Feed", tip: "Ops feed", timeAxis: "design", mediaAxis: "text", component: () => null }] });
    await mount();
    const link = container.querySelector<HTMLAnchorElement>('[data-testid="inbox-ops-feed-link"]');
    expect(link).not.toBeNull();
    act(() => link!.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true })));
    let viewMode = "";
    const Probe = () => { viewMode = useSelection().viewMode; return null; };
    const probeRoot = createRoot(document.createElement("div"));
    act(() => probeRoot.render(<Probe />));
    expect(viewMode).toBe("ops-feed");
    act(() => probeRoot.unmount());
  });

  /** @implements COM-356 */
  it("mounts the duty summary panel in the Inbox header", async () => {
    mockServer(() => {});
    mcp.listTools.mockResolvedValueOnce([{ name: "duty_summary_get" }]);
    await mount();

    const header = container.querySelector('[data-testid="inbox-header"]');
    expect(header?.querySelector('[data-testid="duty-summary-panel"]')).not.toBeNull();
    expect(container.querySelectorAll('[data-testid="duty-summary-panel"]')).toHaveLength(1);
  });

  it("shows a question row with the kind, source, title and only the Answer action", async () => {
    mockServer(() => {});
    await mount();

    expect(rows()).toHaveLength(1);
    const row = rows()[0];
    expect(row.querySelector(".owner-inbox-screen-row-kind")?.textContent).toBe("Question");
    expect(row.querySelector(".owner-inbox-screen-row-source")?.textContent).toBe("analyst");
    expect(row.querySelector(".owner-inbox-screen-row-title")?.textContent).toBe("Which option?");
    expect(actionButtons(row).map((b) => b.textContent)).toEqual(["Answer"]);
  });

  it("answers from the row and drops it out of the active list without a reload", async () => {
    mockServer((id, text) => {
      questions = questions.map((q) => (q.id === id ? { ...q, status: "answered", answer: text } : q));
    });
    await mount();

    click(actionButtons(rows()[0])[0]);
    const input = container.querySelector<HTMLInputElement>(".owner-inbox-screen-row-answer-input")!;
    await type(input, "option B");
    const send = actionButtons(rows()[0]).find((b) => b.textContent === "Send")!;
    await act(async () => {
      send.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      await Promise.resolve();
    });
    await act(async () => {
      await Promise.resolve();
    });

    expect(callToolJson).toHaveBeenCalledWith("answer_question", { question_id: "Q-1", answer: "option B" });
    // The answered question is now the `answered_closed` kind, which the
    // default filter hides — the row left the active list on its own.
    expect(rows()).toHaveLength(0);
  });

  it("keeps the row and shows the error when the action fails", async () => {
    callToolJson.mockImplementation(async (tool: string) => {
      if (tool === "inbox") return { open_count: questions.length, questions };
      throw new Error("read-only server");
    });
    await mount();

    click(actionButtons(rows()[0])[0]);
    const input = container.querySelector<HTMLInputElement>(".owner-inbox-screen-row-answer-input")!;
    await type(input, "option B");
    const send = actionButtons(rows()[0]).find((b) => b.textContent === "Send")!;
    await act(async () => {
      send.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      await Promise.resolve();
    });

    expect(rows()).toHaveLength(1);
    expect(rows()[0].querySelector(".owner-inbox-screen-row-error")?.textContent).toContain("read-only server");
  });
});
