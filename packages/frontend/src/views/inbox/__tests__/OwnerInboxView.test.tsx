// @vitest-environment jsdom
/**
 * @implements WID-044
 * @implements WID-045
 * @implements WID-170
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
import { RightDetailPanelProvider } from "@/layout/RightDetailPanel";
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

  /** @implements WID-170 — AC-1 */
  it("decisions and incoming streams", async () => {
    type IncomingStub = {
      id: string;
      channel: string;
      sender: string;
      time: string;
      short_text: string;
      attachments?: Array<string | { name: string; url?: string; content_type?: string }>;
      state: "new" | "in_analysis" | "turned_into_changes" | "merged" | "declined";
      changed_elements?: string[];
      merged_into?: string;
      decline_reason?: string;
      looks_like?: string;
      related_sources?: string[];
    };

    let incoming: IncomingStub[] = [
      {
        id: "SRC-401",
        channel: "email",
        sender: "customer@example.com",
        time: "2026-10-14T10:05:00Z",
        short_text: "Invoice PDF fails to export",
        attachments: [{ name: "trace.pdf", url: "/files/trace.pdf", content_type: "application/pdf" }],
        state: "new",
        looks_like: "SRC-112",
        related_sources: ["SRC-112"],
      },
      {
        id: "SRC-402",
        channel: "slack",
        sender: "@alice",
        time: "2026-10-14T10:04:00Z",
        short_text: "Checkout timeout spike from log detector",
        attachments: ["stack.log"],
        state: "new",
        looks_like: "SRC-112",
      },
      {
        id: "SRC-403",
        channel: "jira",
        sender: "bob",
        time: "2026-10-14T10:03:00Z",
        short_text: "Low priority cosmetic tweak",
        state: "new",
      },
      {
        id: "SRC-404",
        channel: "document",
        sender: "pm",
        time: "2026-10-14T09:50:00Z",
        short_text: "Updated billing tax rules",
        state: "turned_into_changes",
        changed_elements: ["REQ-42", "COM-9"],
      },
      {
        id: "SRC-405",
        channel: "screen",
        sender: "owner",
        time: "2026-10-14T09:40:00Z",
        short_text: "Already tracked remark",
        state: "merged",
        merged_into: "SRC-112",
      },
      {
        id: "SRC-406",
        channel: "log_detector",
        sender: "detector",
        time: "2026-10-14T09:30:00Z",
        short_text: "Transient staging probe noise",
        state: "declined",
        decline_reason: "Transient probe noise",
      },
    ];

    callToolJson.mockImplementation(async (tool: string, args: Record<string, unknown>) => {
      if (tool === "inbox") {
        return {
          open_count: questions.length,
          open_count_owner: questions.length,
          open_count_team: 0,
          questions,
          incoming_count: incoming.filter((s) => s.state === "new").length,
          incoming,
        };
      }
      if (tool === "list_all_elements") {
        return { elements: [{ id: "SRC-112" }, { id: "REQ-42" }, { id: "COM-9" }] };
      }
      if (tool === "triage_incoming_signal") {
        const id = String(args.signal_id);
        const action = String(args.action);
        if (action === "accept") {
          incoming = incoming.map((s) => (s.id === id ? { ...s, state: "in_analysis" } : s));
          return { status: "ok", state: "in_analysis" };
        }
        if (action === "merge") {
          const target = String(args.target_source_id);
          incoming = incoming.map((s) => (s.id === id ? { ...s, state: "merged", merged_into: target } : s));
          return { status: "ok", state: "merged", merged_into: target };
        }
        if (action === "decline") {
          const reason = String(args.reason);
          incoming = incoming.map((s) => (s.id === id ? { ...s, state: "declined", decline_reason: reason } : s));
          return { status: "ok", state: "declined", decline_reason: reason };
        }
        if (action === "ask_sender") {
          return { status: "ok", channel: "email", sent: true };
        }
      }
      throw new Error(`unexpected tool ${tool}`);
    });

    await act(async () => {
      root = createRoot(container);
      root.render(
        <RightDetailPanelProvider>
          <OwnerInboxView selectedId={null} onSelect={() => {}} />
        </RightDetailPanelProvider>,
      );
    });
    await act(async () => {
      for (let i = 0; i < 6; i++) await Promise.resolve();
    });

    // One-door rule (E5): single inbox call serves both Decisions and Incoming streams.
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "inbox")).toHaveLength(1);

    // Streams switcher (WID-170) shows Decisions and Incoming with their own counters (E1).
    const streamsBar = container.querySelector('[data-spec-id="WID-170"]');
    expect(streamsBar).not.toBeNull();
    expect(container.querySelector('[data-testid="inbox-stream-count-decisions"]')?.textContent).toBe("1");
    expect(container.querySelector('[data-testid="inbox-stream-count-incoming"]')?.textContent).toBe("3");

    // Switch to Incoming stream.
    const incomingTab = container.querySelector<HTMLButtonElement>('[data-testid="inbox-stream-tab-incoming"]')!;
    click(incomingTab);

    const incomingRows = () => [...container.querySelectorAll<HTMLElement>('[data-testid="inbox-incoming-row"]')];
    const rowById = (id: string) => incomingRows().find((r) => r.getAttribute("data-signal-id") === id)!;

    expect(incomingRows()).toHaveLength(6);

    // Signal metadata, attachments, state and «looks like SRC-…» hint (E2, E3).
    const r401 = rowById("SRC-401");
    expect(r401.querySelector('[data-testid="incoming-signal-channel"]')?.textContent).toBe("email");
    expect(r401.querySelector('[data-testid="incoming-signal-sender"]')?.textContent).toBe("customer@example.com");
    expect(r401.querySelector('[data-testid="incoming-signal-text"]')?.textContent).toContain("Invoice PDF fails to export");
    expect(r401.querySelector('[data-testid="incoming-signal-attachments"]')?.textContent).toContain("trace.pdf");
    expect(r401.querySelector('[data-testid="incoming-signal-state"]')?.textContent).toBe("New");
    expect(r401.querySelector('[data-testid="incoming-signal-looks-like"]')?.textContent).toBe("Looks like SRC-112");
    expect(r401.querySelector('[data-testid="incoming-signal-time"]')?.textContent).not.toBe("—");

    // Lifecycle outcomes: turned into changes (element links), merged into SRC-…, declined (with reason).
    expect(rowById("SRC-404").querySelector('[data-testid="incoming-signal-state"]')?.textContent).toBe("Turned into changes");
    expect(rowById("SRC-404").querySelector('[data-testid="incoming-signal-changed-elements"]')?.textContent).toContain("REQ-42");
    expect(rowById("SRC-404").querySelector('[data-testid="incoming-signal-changed-elements"]')?.textContent).toContain("COM-9");
    expect(rowById("SRC-405").querySelector('[data-testid="incoming-signal-merged-into"]')?.textContent).toBe("Merged into SRC-112");
    expect(rowById("SRC-406").querySelector('[data-testid="incoming-signal-decline-reason"]')?.textContent).toBe(
      "Declined: Transient probe noise",
    );

    // Open SRC-401 in the detail panel and verify metadata + triage actions move into the panel.
    act(() => r401.dispatchEvent(new MouseEvent("click", { bubbles: true })));
    const panel = container.querySelector<HTMLElement>('[data-testid="incoming-details-panel"]')!;
    expect(panel).not.toBeNull();
    expect(panel.querySelector('[data-testid="incoming-detail-channel"]')?.textContent).toBe("email");
    expect(panel.querySelector('[data-testid="incoming-detail-sender"]')?.textContent).toBe("customer@example.com");
    expect(panel.querySelector('[data-testid="incoming-detail-looks-like"]')?.textContent).toContain("Looks like SRC-112");
    expect(panel.querySelector('[data-testid="incoming-detail-attachments"]')?.textContent).toContain("trace.pdf");
    expect([...panel.querySelectorAll<HTMLButtonElement>(".inbox-details-panel-action")].map((b) => b.textContent)).toEqual([
      "Accept as source",
      "Merge",
      "Decline",
      "Ask sender",
    ]);

    // Triage action 1: Accept as source from detail panel -> moves to In analysis and drops counter.
    const acceptBtn = [...panel.querySelectorAll<HTMLButtonElement>(".inbox-details-panel-action")].find(
      (b) => b.textContent === "Accept as source",
    )!;
    await act(async () => {
      acceptBtn.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      for (let i = 0; i < 6; i++) await Promise.resolve();
    });
    expect(callToolJson).toHaveBeenCalledWith("triage_incoming_signal", { signal_id: "SRC-401", action: "accept" });
    expect(rowById("SRC-401").querySelector('[data-testid="incoming-signal-state"]')?.textContent).toBe("In analysis");
    expect(container.querySelector('[data-testid="inbox-stream-count-incoming"]')?.textContent).toBe("2");

    // Triage action 2: Ask sender via same channel from detail panel.
    const askBtn = [...panel.querySelectorAll<HTMLButtonElement>(".inbox-details-panel-action")].find(
      (b) => b.textContent === "Ask sender",
    )!;
    click(askBtn);
    const askInput = panel.querySelector<HTMLInputElement>('[data-testid="incoming-triage-ask-input"]')!;
    await type(askInput, "Could you attach the invoice ID?");
    const askSubmit = panel.querySelector<HTMLButtonElement>('[data-testid="incoming-triage-submit"]')!;
    await act(async () => {
      askSubmit.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      for (let i = 0; i < 6; i++) await Promise.resolve();
    });
    expect(callToolJson).toHaveBeenCalledWith("triage_incoming_signal", {
      signal_id: "SRC-401",
      action: "ask_sender",
      question: "Could you attach the invoice ID?",
    });
    expect(panel.querySelector('[data-testid="incoming-signal-notice"]')?.textContent).toContain("via email");

    // Triage action 3: Merge SRC-402 inline (prefilled with looks_like SRC-112).
    const mergeBtn = actionButtons(rowById("SRC-402")).find((b) => b.textContent === "Merge")!;
    click(mergeBtn);
    const mergeInput = rowById("SRC-402").querySelector<HTMLInputElement>('[data-testid="incoming-triage-merge-input"]')!;
    expect(mergeInput.value).toBe("SRC-112");
    const mergeSubmit = rowById("SRC-402").querySelector<HTMLButtonElement>('[data-testid="incoming-triage-submit"]')!;
    await act(async () => {
      mergeSubmit.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      for (let i = 0; i < 6; i++) await Promise.resolve();
    });
    expect(callToolJson).toHaveBeenCalledWith("triage_incoming_signal", {
      signal_id: "SRC-402",
      action: "merge",
      target_source_id: "SRC-112",
    });
    expect(rowById("SRC-402").querySelector('[data-testid="incoming-signal-merged-into"]')?.textContent).toBe(
      "Merged into SRC-112",
    );
    expect(container.querySelector('[data-testid="inbox-stream-count-incoming"]')?.textContent).toBe("1");

    // Triage action 4: Decline SRC-403 with reason.
    const declineBtn = actionButtons(rowById("SRC-403")).find((b) => b.textContent === "Decline")!;
    click(declineBtn);
    const declineInput = rowById("SRC-403").querySelector<HTMLInputElement>('[data-testid="incoming-triage-decline-input"]')!;
    await type(declineInput, "Out of scope");
    const declineSubmit = rowById("SRC-403").querySelector<HTMLButtonElement>('[data-testid="incoming-triage-submit"]')!;
    await act(async () => {
      declineSubmit.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      for (let i = 0; i < 6; i++) await Promise.resolve();
    });
    expect(callToolJson).toHaveBeenCalledWith("triage_incoming_signal", {
      signal_id: "SRC-403",
      action: "decline",
      reason: "Out of scope",
    });
    expect(rowById("SRC-403").querySelector('[data-testid="incoming-signal-decline-reason"]')?.textContent).toBe(
      "Declined: Out of scope",
    );
    expect(container.querySelector('[data-testid="inbox-stream-count-incoming"]')?.textContent).toBe("0");
  });
});
