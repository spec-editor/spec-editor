// @vitest-environment jsdom
/**
 * Unit and DOM tests for IncomingBacklogBreakdown (CON-218).
 *
 * Verifies grouping of draft sources waiting before analysis into the four
 * categories (Human/Feature Sources, Split Child Sources, SRC-BUG-* Bugs,
 * Auto-Audit Findings), approved vs unapproved counts, and one-click filters.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { invalidateElementList } from "@/mcp/elementList";
import { getSelectedId, useSelection } from "@/shell/selection";
import {
  INCOMING_BACKLOG_CATEGORY_LABELS,
  IncomingBacklogBreakdown,
  renderIncomingBacklogBreakdown,
  type RawSourceElementSummary,
} from "../IncomingBacklogBreakdown";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const { callToolJson, mockMcp } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mockMcp: { callToolJson } };
});

vi.mock("@/mcp/McpContext", () => ({
  useMcp: () => mockMcp,
}));

let container: HTMLDivElement;
let root: Root;

const SAMPLE_ELEMENTS: RawSourceElementSummary[] = [
  // Human/Feature Sources: 2 approved, 1 unapproved
  {
    id: "SRC-101",
    aspect: "sources",
    element_type: "source",
    title: "Add compact queues summary view",
    status: "draft",
  },
  {
    id: "SRC-102",
    aspect: "sources",
    element_type: "source",
    title: "Export dashboard table as CSV",
    status: "draft",
  },
  {
    id: "SRC-103",
    aspect: "sources",
    element_type: "source",
    title: "Keyboard shortcut for trace filter",
    status: "draft",
  },
  // Split Child Sources: 1 approved (inherited author_kind=human), 2 unapproved
  {
    id: "SRC-201",
    aspect: "sources",
    element_type: "source",
    title: "Unified queues panel (part SRC-201)",
    status: "draft",
    parent: "SRC-200",
    derived_from: ["SRC-200"],
  },
  {
    id: "SRC-202",
    aspect: "sources",
    element_type: "source",
    title: "Unified queues panel (part SRC-202)",
    status: "draft",
    parent: "SRC-200",
    derived_from: ["SRC-200"],
  },
  {
    id: "SRC-203",
    aspect: "sources",
    element_type: "source",
    title: "Unified queues panel (uncovered SRC-203)",
    status: "draft",
    derived_from: ["SRC-200"],
  },
  // SRC-BUG-* Bugs: 1 approved, 1 unapproved (even when derived_from is set)
  {
    id: "SRC-BUG-301",
    aspect: "sources",
    element_type: "source",
    title: "Null pointer when timeline window is empty",
    status: "draft",
    derived_from: ["SRC-101"],
  },
  {
    id: "SRC-BUG-302",
    aspect: "sources",
    element_type: "source",
    title: "Stale badge count after closing question",
    status: "draft",
  },
  // Auto-Audit Findings: 1 approved, 2 unapproved
  {
    id: "SRC-401",
    aspect: "sources",
    element_type: "source",
    title: "COM-2125: src/providers/role_tools.py",
    status: "draft",
  },
  {
    id: "SRC-402",
    aspect: "sources",
    element_type: "source",
    title: "Confirmed source SRC-778 has open elements COM-1809",
    status: "draft",
  },
  {
    id: "SRC-403",
    aspect: "sources",
    element_type: "source",
    title: "Missing cross-aspect links batch",
    status: "draft",
    tags: ["auto-audit"],
  },
  // Excluded records: reviewed, deprecated split parent, declined draft, non-source element
  {
    id: "SRC-900",
    aspect: "sources",
    element_type: "source",
    title: "Already analyzed source",
    status: "reviewed",
  },
  {
    id: "SRC-200",
    aspect: "sources",
    element_type: "source",
    title: "Retired split parent",
    status: "draft",
    tags: ["split_into_children"],
  },
  {
    id: "SRC-901",
    aspect: "sources",
    element_type: "source",
    title: "Declined incoming draft",
    status: "draft",
  },
  {
    id: "COM-500",
    aspect: "modules",
    element_type: "component",
    title: "Draft component not a source",
    status: "draft",
  },
];

const SAMPLE_ATTRIBUTES: Record<string, Record<string, unknown>> = {
  "SRC-101": { author_kind: "human", owner_approved: true },
  "SRC-102": { approved_by: { actor: "human:owner" } },
  "SRC-103": { author_kind: "human", owner_approved: false },
  "SRC-201": { author_kind: "human", owner_approved: true },
  "SRC-202": { author_kind: "human", owner_approved: false },
  "SRC-203": {},
  "SRC-BUG-301": { owner_approved: true },
  "SRC-BUG-302": { owner_approved: false },
  "SRC-401": {},
  "SRC-402": {},
  "SRC-403": { owner_approved: true },
  "SRC-901": { incoming_triage: { action: "decline", state: "declined" } },
};

const SAMPLE_INCOMING = [
  {
    id: "SRC-401",
    channel: "document",
    sender: "agent:code-reviewer",
    short_text: "Rule COM-2125 is violated at src/providers/role_tools.py:12.",
    state: "new",
  },
  {
    id: "SRC-901",
    channel: "document",
    sender: "human:cli",
    short_text: "Declined incoming draft",
    state: "declined",
  },
];

function mockDefaultBackend() {
  callToolJson.mockImplementation(async (tool: string, args?: Record<string, unknown>) => {
    if (tool === "list_all_elements") {
      return { elements: SAMPLE_ELEMENTS };
    }
    if (tool === "element_attributes") {
      const ids = (args?.element_ids as string[] | undefined) ?? [];
      return {
        attributes: Object.fromEntries(ids.map((id) => [id, SAMPLE_ATTRIBUTES[id] ?? {}])),
      };
    }
    if (tool === "inbox") {
      return { incoming: SAMPLE_INCOMING, incoming_count: 1 };
    }
    throw new Error(`Unexpected MCP tool: ${tool}`);
  });
}

async function flush() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
  });
}

function visibleRowIds(): string[] {
  return [...container.querySelectorAll("[data-testid^='incoming-source-row-']")].map((el) =>
    (el.getAttribute("data-testid") ?? "").replace("incoming-source-row-", ""),
  );
}

beforeEach(() => {
  invalidateElementList();
  callToolJson.mockReset();
  mockDefaultBackend();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => {
    root.unmount();
  });
  container.remove();
});

describe("incoming backlog breakdown", () => {
  it("groups draft sources waiting before analysis into four categories with approved and unapproved counts", async () => {
    await act(async () => {
      root.render(renderIncomingBacklogBreakdown());
    });
    await flush();

    const panel = container.querySelector("[data-testid='incoming-backlog-breakdown']");
    expect(panel).not.toBeNull();
    expect(panel?.getAttribute("data-spec-id")).toBe("CON-218");

    // 11 active draft sources waiting before analysis; non-draft, split parent, declined, and COM-* excluded.
    expect(container.querySelector("[data-testid='incoming-backlog-total']")?.textContent).toBe("11 draft");
    expect(visibleRowIds()).toEqual([
      "SRC-101",
      "SRC-102",
      "SRC-103",
      "SRC-201",
      "SRC-202",
      "SRC-203",
      "SRC-BUG-301",
      "SRC-BUG-302",
      "SRC-401",
      "SRC-402",
      "SRC-403",
    ]);

    // Verify exact category labels and approved vs unapproved counts.
    expect(container.textContent).toContain(INCOMING_BACKLOG_CATEGORY_LABELS.human_feature);
    expect(container.textContent).toContain(INCOMING_BACKLOG_CATEGORY_LABELS.split_child);
    expect(container.textContent).toContain(INCOMING_BACKLOG_CATEGORY_LABELS.src_bug);
    expect(container.textContent).toContain(INCOMING_BACKLOG_CATEGORY_LABELS.auto_audit);

    expect(container.querySelector("[data-testid='count-total-human_feature']")?.textContent).toBe("3");
    expect(container.querySelector("[data-testid='filter-human_feature-approved']")?.textContent).toBe("Approved: 2");
    expect(container.querySelector("[data-testid='filter-human_feature-unapproved']")?.textContent).toBe("Unapproved: 1");

    expect(container.querySelector("[data-testid='count-total-split_child']")?.textContent).toBe("3");
    expect(container.querySelector("[data-testid='filter-split_child-approved']")?.textContent).toBe("Approved: 1");
    expect(container.querySelector("[data-testid='filter-split_child-unapproved']")?.textContent).toBe("Unapproved: 2");

    expect(container.querySelector("[data-testid='count-total-src_bug']")?.textContent).toBe("2");
    expect(container.querySelector("[data-testid='filter-src_bug-approved']")?.textContent).toBe("Approved: 1");
    expect(container.querySelector("[data-testid='filter-src_bug-unapproved']")?.textContent).toBe("Unapproved: 1");

    expect(container.querySelector("[data-testid='count-total-auto_audit']")?.textContent).toBe("3");
    expect(container.querySelector("[data-testid='filter-auto_audit-approved']")?.textContent).toBe("Approved: 1");
    expect(container.querySelector("[data-testid='filter-auto_audit-unapproved']")?.textContent).toBe("Unapproved: 2");

    expect(container.querySelector("[data-testid='filter-all-approved']")?.textContent).toBe("Approved (5)");
    expect(container.querySelector("[data-testid='filter-all-unapproved']")?.textContent).toBe("Unapproved (6)");
  });

  it("narrows displayed draft sources via one-click category and approval filters", async () => {
    await act(async () => {
      root.render(<IncomingBacklogBreakdown />);
    });
    await flush();

    // One-click category filter: Split Child Sources
    const splitCatBtn = container.querySelector<HTMLButtonElement>("[data-testid='filter-category-split_child']")!;
    await act(async () => {
      splitCatBtn.click();
    });
    expect(visibleRowIds()).toEqual(["SRC-201", "SRC-202", "SRC-203"]);

    // Clicking the same category filter again resets to all sources
    await act(async () => {
      splitCatBtn.click();
    });
    expect(visibleRowIds()).toHaveLength(11);

    // One-click category + unapproved filter: Auto-Audit Findings -> Unapproved
    const auditUnapprovedBtn = container.querySelector<HTMLButtonElement>(
      "[data-testid='filter-auto_audit-unapproved']",
    )!;
    await act(async () => {
      auditUnapprovedBtn.click();
    });
    expect(visibleRowIds()).toEqual(["SRC-401", "SRC-402"]);

    // One-click category + approved filter: Human/Feature Sources -> Approved
    const humanApprovedBtn = container.querySelector<HTMLButtonElement>(
      "[data-testid='filter-human_feature-approved']",
    )!;
    await act(async () => {
      humanApprovedBtn.click();
    });
    expect(visibleRowIds()).toEqual(["SRC-101", "SRC-102"]);

    // Global one-click Unapproved filter across all categories
    const allUnapprovedBtn = container.querySelector<HTMLButtonElement>("[data-testid='filter-all-unapproved']")!;
    await act(async () => {
      allUnapprovedBtn.click();
    });
    expect(visibleRowIds()).toEqual(["SRC-103", "SRC-202", "SRC-203", "SRC-BUG-302", "SRC-401", "SRC-402"]);

    // Clear filter button restores all 11 draft sources
    const clearBtn = container.querySelector<HTMLButtonElement>("[data-testid='incoming-backlog-clear-filter']")!;
    await act(async () => {
      clearBtn.click();
    });
    expect(visibleRowIds()).toHaveLength(11);
  });

  it("selects a draft source when clicked and handles empty and error states", async () => {
    function SelectionResetter() {
      const { selectElement } = useSelection();
      return (
        <button type="button" data-testid="reset-sel" onClick={() => selectElement(null)}>
          reset
        </button>
      );
    }

    await act(async () => {
      root.render(
        <>
          <SelectionResetter />
          <IncomingBacklogBreakdown />
        </>,
      );
    });
    await flush();

    await act(async () => {
      container.querySelector<HTMLButtonElement>("[data-testid='incoming-source-select-SRC-BUG-301']")?.click();
    });
    expect(getSelectedId()).toBe("SRC-BUG-301");

    // Empty state via explicit sources prop
    await act(async () => {
      root.render(<IncomingBacklogBreakdown sources={[]} />);
    });
    expect(container.querySelector("[data-testid='incoming-backlog-empty']")?.textContent).toContain(
      "No draft sources waiting before analysis.",
    );
    expect(container.querySelector("[data-testid='count-total-human_feature']")?.textContent).toBe("0");

    // Error state and retry recovery
    invalidateElementList();
    callToolJson.mockRejectedValueOnce(new Error("MCP source list failed"));
    await act(async () => {
      root.render(<IncomingBacklogBreakdown />);
    });
    await flush();
    expect(container.textContent).toContain("MCP source list failed");

    mockDefaultBackend();
    const retryBtn = [...container.querySelectorAll("button")].find((b) => b.textContent?.includes("Retry"));
    expect(retryBtn).toBeDefined();
    await act(async () => {
      retryBtn?.click();
    });
    await flush();
    expect(visibleRowIds()).toHaveLength(11);
  });
});
