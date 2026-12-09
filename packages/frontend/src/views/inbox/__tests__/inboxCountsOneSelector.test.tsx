// @vitest-environment jsdom
/**
 * @implements WID-114
 *
 * The Inbox tile of the axis matrix and the header of the Inbox screen read
 * their count off the one shared selector (COM-176), from one answer of the
 * inbox feed; the Inbox screen holds the WID-046 filter bar and the WID-047
 * details panel.
 */
import { act } from "react";
import { RightDetailPanelProvider } from "@/layout/RightDetailPanel";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AxisMatrix } from "@/components/AxisMatrix";
import { registerSection } from "@/shell/registry";
import { resetOwnerInboxSnapshot } from "@/shell/ownerInboxSelector";
import { OwnerInboxView } from "../OwnerInboxView";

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

const question = (id: string) => ({
  id,
  agent: "analyst",
  question: `Question ${id}`,
  status: "open",
  audience: "owner",
  timestamp: "2026-10-12T10:00:00Z",
});

let container: HTMLDivElement;
let root: Root | undefined;

beforeEach(() => {
  resetOwnerInboxSnapshot();
  callToolJson.mockReset();
  callToolJson.mockImplementation(async (tool: string) => {
    if (tool === "inbox") return { open_count: 2, open_count_owner: 2, open_count_team: 0, questions: [question("Q-1"), question("Q-2")] };
    throw new Error(`unexpected tool ${tool}`);
  });
  registerSection({
    id: "spec",
    label: "Spec",
    order: 0,
    views: [{ id: "diagram", label: "Diagram", tip: "d", component: () => null, timeAxis: "design", mediaAxis: "text" }],
  } as never);
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
});

describe("WID-114", () => {
  it("inbox counts share one selector", async () => {
    await act(async () => {
      root = createRoot(container);
      root.render(
        <RightDetailPanelProvider>
          <AxisMatrix value="inbox" onChange={() => {}} onOpenInbox={() => {}} />
          <OwnerInboxView selectedId={null} onSelect={() => {}} />
        </RightDetailPanelProvider>,
      );
    });
    await act(async () => {
      for (let i = 0; i < 10; i++) await Promise.resolve();
    });

    // One feed request serves both the tile and the screen header.
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "inbox")).toHaveLength(1);
    expect(container.querySelector('[data-testid="axis-inbox-count"]')?.textContent).toBe("2");
    expect(container.querySelector('[data-testid="inbox-owner-count"]')?.textContent).toBe("Owner questions (2)");

    // The one Inbox screen holds the WID-046 filter bar and the WID-047 panel.
    const screen = container.querySelector('[data-testid="view-inbox"]')!;
    expect(screen.querySelectorAll('[data-spec-id="WID-046"]')).toHaveLength(1);
    const row = screen.querySelector<HTMLElement>(".owner-inbox-screen-row")!;
    act(() => row.dispatchEvent(new MouseEvent("click", { bubbles: true })));
    expect(screen.querySelectorAll('[data-spec-id="WID-047"]')).toHaveLength(0);
    expect(container.querySelectorAll('.panel-right [data-spec-id="WID-047"]')).toHaveLength(1);
    expect(container.querySelectorAll('[data-spec-id="WID-046"]')).toHaveLength(1);
  });
});
