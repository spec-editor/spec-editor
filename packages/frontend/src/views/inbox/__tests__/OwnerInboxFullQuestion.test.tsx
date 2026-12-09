// @vitest-environment jsdom
/**
 * The Inbox feed carries only a question's first line; opening the row reads
 * the whole question once (`get_question`) and the details panel shows it.
 */
import { act } from "react";
import { RightDetailPanelProvider } from "@/layout/RightDetailPanel";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { OwnerInboxView } from "../OwnerInboxView";
import { resetOwnerInboxSnapshot } from "@/shell/ownerInboxSelector";
import { fetchElementTree, invalidateElementList } from "@/mcp/elementList";
import { defaultViewForSection } from "@/components/ViewSwitcher";
import { ElementDiscuss } from "@/components/ElementDiscussChat";
import { requestElementChat } from "@/shell/elementChat";

const { callToolJson, mcp, selectElement, setViewMode } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mcp: { callToolJson, listTools: vi.fn().mockResolvedValue([]) }, selectElement: vi.fn(), setViewMode: vi.fn() };
});

vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/shell/selection", () => ({ useSelection: () => ({ selectElement, setViewMode, navigateTo: vi.fn() }) }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.stubGlobal(
  "EventSource",
  class {
    addEventListener() {}
    removeEventListener() {}
    close() {}
  },
);

const FIRST_LINE = "Which storage should the export use?";
const FULL_TEXT = `${FIRST_LINE}\nThe second paragraph only the full question has.`;

let container: HTMLDivElement;
let root: Root | undefined;

async function mount(selectedId: string | null) {
  await act(async () => {
    root = createRoot(container);
    root.render(<RightDetailPanelProvider><OwnerInboxView selectedId={selectedId} onSelect={renderSelection} /></RightDetailPanelProvider>);
  });
  await act(async () => {
    // The shared tree waits one task to reuse a full-list request from the shell.
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

function renderSelection(selectedId: string) {
  root?.render(<RightDetailPanelProvider><OwnerInboxView selectedId={selectedId} onSelect={renderSelection} /></RightDetailPanelProvider>);
}

beforeEach(() => {
  requestElementChat(null);
  window.history.replaceState(null, "", "/");
  resetOwnerInboxSnapshot();
  invalidateElementList();
  selectElement.mockReset();
  setViewMode.mockReset();
  callToolJson.mockReset();
  callToolJson.mockImplementation(async (tool: string, args: Record<string, unknown>) => {
    if (tool === "list_all_elements") return { elements: [{ id: "COM-220" }, { id: "SRC-BUG-179" }] };
    if (tool === "inbox") {
      return {
        open_count: 1,
        questions: [
          {
            id: "Q-7",
            agent: "analyst",
            question: FIRST_LINE,
            truncated: true,
            options: [],
            status: "open",
            timestamp: "2026-10-06T10:00:00+00:00",
          },
        ],
      };
    }
    if (tool === "get_question") {
      return { status: "ok", question: { id: args.question_id, question: FULL_TEXT, options: [], context: {} } };
    }
    return {};
  });
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  requestElementChat(null);
  container.remove();
  root = undefined;
});

describe("OwnerInboxView — full question on open", () => {
  /** @implements CON-045 */
  it("hands the full Inbox question and source to Discuss with the registry manager", async () => {
    callToolJson.mockImplementation(async (tool: string, args: Record<string, unknown>) => {
      if (tool === "list_all_elements") return { elements: [{ id: "MOD-1" }] };
      if (tool === "inbox") return {
        open_count_owner: 1,
        questions: [{ id: "Q-7", agent: "analyst", source: "MOD-1", question: FIRST_LINE, truncated: true, status: "open" }],
      };
      if (tool === "get_question") return { question: { id: args.question_id, question: FULL_TEXT } };
      if (tool === "spec_editor_system" && args.command === "list_agents")
        return { agents: [{ key: "configured-product-lead", role: "analysis-coordinator" }] };
      if (tool === "spec_editor_system" && args.command === "chat_open")
        return { threads: { "MOD-1": { thread: "MOD-1", turns: [] } }, is_owner: true, ladder_size: 0 };
      if (tool === "spec_editor_system" && args.command === "chat") return { status: "ok", reply: "Manager reply" };
      return {};
    });
    await mount(null);
    const discuss = [...container.querySelectorAll<HTMLButtonElement>(".owner-inbox-screen-row-action")]
      .find((button) => button.textContent === "Discuss");
    expect(discuss).toBeDefined();
    await act(async () => discuss!.click());
    await act(async () => root!.render(<ElementDiscuss elementId="MOD-1" />));
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "get_question")).toHaveLength(1);
    expect(callToolJson.mock.calls.filter(([tool, args]) => tool === "spec_editor_system" && args.command === "chat"))
      .toEqual([["spec_editor_system", expect.objectContaining({
        command: "chat", agent: "configured-product-lead", element_id: "MOD-1", message: FULL_TEXT, history: [],
      }), undefined]]);
    expect(container.querySelector('[data-testid="element-chat-user"]')?.textContent).toBe(FULL_TEXT);
    expect(container.querySelector('[data-testid="element-chat-assistant"]')?.textContent).toBe("Manager reply");
  });

  it("does not read any full question for rows nobody opened", async () => {
    await mount(null);
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "get_question")).toHaveLength(0);
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "read_element")).toHaveLength(0);
    expect(container.querySelector(".owner-inbox-screen-row-text")?.textContent).toBe(FIRST_LINE);
  });

  it("reads the opened row's question once and shows the full text", async () => {
    await mount("Q-7");
    const calls = callToolJson.mock.calls.filter(([tool]) => tool === "get_question");
    expect(calls).toEqual([["get_question", { question_id: "Q-7" }]]);
    expect(container.querySelector(".inbox-details-panel")?.textContent).toContain(
      "The second paragraph only the full question has.",
    );
  });

  it("inbox question identifiers render as links using the shared list and lazy question details", async () => {
    const fullText = "Full details refer to COM-220, SRC-BUG-179 and COM-999.";
    callToolJson.mockImplementation(async (tool: string, args: Record<string, unknown>) => {
      if (tool === "list_all_elements") return { elements: [{ id: "COM-220" }, { id: "SRC-BUG-179" }] };
      if (tool === "inbox") return {
        open_count: 1,
        questions: [{ id: "Q-7", agent: "analyst", question: FIRST_LINE, truncated: true, options: [], status: "open" }],
      };
      if (tool === "get_question") return { question: { id: args.question_id, question: fullText } };
      return {};
    });
    // Another shell reader already has the shared list in flight.
    const shared = fetchElementTree(mcp);
    await mount(null);
    await shared;
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "get_question")).toHaveLength(0);
    await act(async () => (container.querySelector(".owner-inbox-screen-row") as HTMLElement).click());
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "get_question")).toEqual([["get_question", { question_id: "Q-7" }]]);
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "list_all_elements")).toEqual([["list_all_elements", { fields: "tree" }, { coalesce: false }]]);
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "read_element")).toHaveLength(0);
    const panel = container.querySelector(".inbox-details-panel")!;
    expect(panel.textContent).toContain(fullText);
    const links = [...panel.querySelectorAll<HTMLElement>('[data-testid="element-link"]')];
    expect(links.map((link) => link.textContent)).toEqual(["COM-220", "SRC-BUG-179"]);
    act(() => links[0].click());
    expect(selectElement).toHaveBeenCalledWith("COM-220");
    expect(setViewMode).toHaveBeenCalledWith(defaultViewForSection("spec"));
    // Reopening uses the question cache.
    await act(async () => (panel.querySelector(".inbox-details-panel-close") as HTMLElement).click());
    await act(async () => (container.querySelector(".owner-inbox-screen-row") as HTMLElement).click());
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "get_question")).toHaveLength(1);
  });

  it("inbox question identifiers render as links without reads for empty Owner and hidden history", async () => {
    const questions = Array.from({ length: 200 }, (_, index) => ({
      id: `Q-${index + 1000}`,
      agent: "validator",
      question: `Historical question COM-${index + 1000} SRC-BUG-${index + 1000}`,
      truncated: true,
      status: "answered",
      audience: index % 2 ? "owner" : "team",
    }));
    callToolJson.mockImplementation(async (tool: string) => {
      if (tool === "list_all_elements") return { elements: [{ id: "COM-220" }] };
      if (tool === "inbox") return { open_count: 1, open_count_owner: 0, open_count_team: 1, questions: [
        ...questions,
        { id: "Q-TEAM", agent: "validator", question: "Please review COM-220 COM-999", truncated: true, status: "open", audience: "team" },
      ] };
      return {};
    });
    await mount(null);
    expect(container.querySelectorAll(".owner-inbox-screen-row")).toHaveLength(0);
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "list_all_elements")).toHaveLength(1);
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "read_element" || tool === "get_question")).toHaveLength(0);
  });
});
