// @vitest-environment jsdom
/**
 * WID-088 AC-2: every coverage matrix cell equals the value the Traceability
 * Matrix Report returns (same `coverage_divergence` data, no second computation).
 *
 * @implements WID-088
 * @implements CON-026
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { uiText } from "@/config/uiPresentation";
import { invalidateElementList } from "@/mcp/elementList";
import { CoverageMatrix } from "../CoverageMatrix";
import { CoverageReport } from "@/components/reports/CoverageReport";
import type { ElementSummary } from "@/graph/types";

const DIVERGENCE = {
  dead_paths: { "REQ-2": ["gone.py"] },
  confirmed_without_implements: ["REQ-2"],
  dangling_implements: [],
  implements_share: {},
};
const ELEMENTS = ["REQ-1", "REQ-2"].map((id) => ({
  id,
  title: id,
  element_type: "requirement",
  aspect: "requirements",
  status: "confirmed",
  parent: null,
  children: [],
  relationships: {},
  attributes: {},
})) as unknown as ElementSummary[];

// One stable client, like the real context value: a fresh object per render
// re-runs every `[mcp]` effect and never settles.
const { callToolJson, mcp } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mcp: { callToolJson } };
});
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  invalidateElementList();
  callToolJson.mockReset();
  callToolJson.mockImplementation(async (tool: string) =>
    tool === "coverage_divergence" ? DIVERGENCE : { elements: ELEMENTS },
  );
  container = document.createElement("div");
  document.body.appendChild(container);
});
afterEach(() => {
  act(() => root?.unmount());
  container.remove();
});

async function render(node: React.ReactNode) {
  await act(async () => {
    root = createRoot(container);
    root.render(node);
  });
  // The light element list waits one task before it asks (REQ-073).
  // Two ticks: the wait, then the answer's own promise chain under load.
  for (let i = 0; i < 2; i++) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

describe("coverage matrix", () => {
  it("pages at 60 rows and clears the cell drill-down when paging", async () => {
    const elements = Array.from({ length: 62 }, (_, i) => ({ ...ELEMENTS[0], id: `PAGE-${i}`, title: `PAGE-${i}` }));
    const showPopover = vi.fn();
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    Object.defineProperty(HTMLElement.prototype, "showPopover", { configurable: true, value: showPopover });
    try {
      await render(<CoverageMatrix elements={elements} aspect={null} onSelect={() => {}} />);
      const rows = () => container.querySelectorAll('[data-testid="coverage-matrix-row"]');
      expect(rows()).toHaveLength(60);
      act(() => (rows()[0].querySelectorAll("td")[1] as HTMLElement).click());
      expect(showPopover).toHaveBeenCalledOnce();
      // CON-026: each entry shows the element id and its title.
      expect(container.querySelector('[data-testid="coverage-matrix-drill"] li code')?.textContent).toBe("PAGE-0");
      expect(container.querySelector('[data-testid="coverage-matrix-drill"] li')?.textContent).toBe("PAGE-0 PAGE-0");
      const buttons = () => [...container.querySelectorAll<HTMLButtonElement>('.coverage-matrix-paging button')];
      await act(async () => buttons()[1].click());
      expect(rows()).toHaveLength(2);
      expect(rows()[0].textContent).toContain("PAGE-60");
      expect(container.querySelector('[data-testid="coverage-matrix-drill"]')).toBeNull();
      expect(buttons()[1].disabled).toBe(true);
      await act(async () => buttons()[0].click());
      expect(rows()).toHaveLength(60);
      expect(rows()[0].textContent).toContain("PAGE-0");
    } finally {
      Reflect.deleteProperty(HTMLElement.prototype, "showPopover");
      vi.unstubAllGlobals();
    }
  });

  /** @implements CON-026 */
  it("drill entry opens its element; closing the popover drops the list; only count cells are clickable", async () => {
    const onSelect = vi.fn();
    Object.defineProperty(HTMLElement.prototype, "showPopover", { configurable: true, value: vi.fn() });
    try {
      await render(<CoverageMatrix elements={ELEMENTS} aspect={null} onSelect={onSelect} />);
      const req1 = cells("REQ-1");
      expect(req1[1].classList.contains("coverage-matrix-count")).toBe(true);
      expect(cells("REQ-2")[1].classList.contains("coverage-matrix-count")).toBe(false);
      act(() => (req1[1] as HTMLElement).click());
      expect(onSelect).not.toHaveBeenCalled();
      const drill = () => container.querySelector('[data-testid="coverage-matrix-drill"]');
      const toggle = (state: string) => Object.assign(new Event("toggle"), { newState: state });
      act(() => drill()!.dispatchEvent(toggle("closed")));
      expect(drill()).toBeNull();
      act(() => (cells("REQ-1")[1] as HTMLElement).click());
      act(() => drill()!.querySelector<HTMLButtonElement>('[data-testid="coverage-matrix-drill-entry"]')!.click());
      expect(onSelect).toHaveBeenCalledExactlyOnceWith("REQ-1");
      expect(drill()).toBeNull();
    } finally {
      Reflect.deleteProperty(HTMLElement.prototype, "showPopover");
    }
  });

  it("cell values equal the traceability report data", async () => {
    await render(<CoverageMatrix elements={ELEMENTS} aspect={null} onSelect={() => {}} />);
    const rows = [...container.querySelectorAll('[data-testid="coverage-matrix-row"]')];
    const cell = (r: Element, i: number) => Number(r.querySelectorAll("td")[i + 1].textContent);
    for (const r of rows) {
      const id = r.querySelector("td")!.textContent!;
      expect(cell(r, 0)).toBe(DIVERGENCE.confirmed_without_implements.includes(id) ? 0 : 1);
      expect(cell(r, 4)).toBe(id in DIVERGENCE.dead_paths ? 1 : 0);
    }
    act(() => root.unmount());
    await render(<CoverageReport onBack={() => {}} />);
    const text = container.textContent!;
    expect(text).toContain(`Elements referencing missing files (${Object.keys(DIVERGENCE.dead_paths).length})`);
    expect(text).toContain(`Tested and confirmed without @implements (${DIVERGENCE.confirmed_without_implements.length})`);
  });

  const el = (id: string, over: Record<string, unknown> = {}) =>
    ({
      id,
      title: id,
      element_type: "requirement",
      aspect: "requirements",
      status: "draft",
      parent: null,
      children: [],
      relationships: {},
      attributes: {},
      ...over,
    }) as unknown as ElementSummary;
  const cells = (id: string) =>
    [...container.querySelectorAll('[data-testid="coverage-matrix-row"]')]
      .find((r) => r.querySelector("td")!.textContent === id)!
      .querySelectorAll("td");

  it("counting rules: tested, acceptance passed and open defects over the subtree", async () => {
    const elements = [
      el("REQ-A", { status: "confirmed", children: ["REQ-A1", "REQ-A2"] }),
      el("REQ-A1", { parent: "REQ-A", status: "draft" }),
      el("REQ-A2", { parent: "REQ-A", status: "confirmed" }),
      el("REQ-B", { status: "confirmed" }),
      el("SRC-BUG-1", { element_type: "bug", aspect: "defects", status: "open", relationships: { violates: [{ target: "REQ-A1" }] } }),
      el("SRC-BUG-2", { element_type: "bug", aspect: "defects", status: "deprecated", relationships: { violates: [{ target: "REQ-A" }] } }),
    ];
    callToolJson.mockImplementation(async (tool: string) =>
      tool === "coverage_divergence"
        ? DIVERGENCE
        : { attributes: { "REQ-A": { acceptance: [{}] }, "REQ-A1": { acceptance: [{}, {}] }, "REQ-A2": { acceptance: [] } } },
    );
    await render(<CoverageMatrix elements={elements} aspect={null} onSelect={() => {}} />);
    const rows = container.querySelectorAll('[data-testid="coverage-matrix-row"]');
    expect(rows.length).toBe(2); // only top-level requirements
    const a = [...cells("REQ-A")].map((c) => c.textContent);
    expect(a.slice(2, 5)).toEqual(["2", "1", "1"]); // tested, passed (REQ-A only), open defects (BUG-1 only)
    const b = [...cells("REQ-B")].map((c) => c.textContent);
    expect(b.slice(2, 5)).toEqual(["0", "0", "0"]);
  });

  /** @implements CON-119 */
  it("coverage matrix tested counts as passed", async () => {
    const elements = [el("REQ-T", { status: "tested" }), el("REQ-D", { status: "draft" })];
    callToolJson.mockImplementation(async (tool: string) =>
      tool === "coverage_divergence" ? DIVERGENCE : { attributes: { "REQ-T": { acceptance: [{}] }, "REQ-D": { acceptance: [{}] } } },
    );
    await render(<CoverageMatrix elements={elements} aspect={null} onSelect={() => {}} />);
    expect(cells("REQ-T")[3].textContent).toBe("1");
    expect(cells("REQ-D")[3].textContent).toBe("0");
  });

  it("report pending: rows render, implemented and stale cells show the loading mark", async () => {
    callToolJson.mockImplementation((tool: string) =>
      tool === "coverage_divergence" ? new Promise(() => {}) : Promise.resolve({ attributes: { "REQ-1": { acceptance: [{}] } } }),
    );
    await render(<CoverageMatrix elements={ELEMENTS} aspect={null} onSelect={() => {}} />);
    const c = cells("REQ-1");
    expect(c.length).toBe(8);
    for (const i of [1, 5]) {
      expect(c[i].getAttribute("data-state")).toBe("loading");
      expect(c[i].textContent).toBe("…");
    }
    expect([c[2].textContent, c[3].textContent, c[4].textContent]).toEqual(["1", "1", "0"]); // REQ-1 is confirmed and has one criterion
  });

  it("waits for all journal pages before colouring run coverage", async () => {
    await render(<CoverageMatrix elements={ELEMENTS} aspect={null} onSelect={() => {}} runFacts={null} />);
    const implemented = cells("REQ-1")[1];
    expect(implemented.getAttribute("data-state")).toBe("loading");
    expect(implemented.classList.contains("health-ok")).toBe(false);
    // Defect counts do not depend on journal confirmation signs.
    expect(cells("REQ-1")[4].textContent).toBe("0");

    await act(async () => {
      root.render(<CoverageMatrix elements={ELEMENTS} aspect={null} onSelect={() => {}} runFacts={new Map([
        ["REQ-1", { events: 1, acceptedLive: false }],
      ])} />);
    });
    expect(implemented.getAttribute("data-state")).toBe("ok");
    expect(implemented.textContent).toBe("1");
    expect(implemented.classList.contains("health-ok")).toBe(true);
    expect(cells("REQ-2")[1].classList.contains("health-hole")).toBe(true);

    // A new observation window must not reuse the preceding window's green.
    await act(async () => {
      root.render(<CoverageMatrix elements={ELEMENTS} aspect={null} onSelect={() => {}} runFacts={null} />);
    });
    expect(implemented.getAttribute("data-state")).toBe("loading");
    expect(implemented.classList.contains("health-ok")).toBe(false);
  });

  it("report rejected: implemented and stale cells show an error, not zero", async () => {
    callToolJson.mockImplementation(async (tool: string) => {
      if (tool === "coverage_divergence") throw new Error("report down");
      return { attributes: {} };
    });
    await render(<CoverageMatrix elements={ELEMENTS} aspect={null} onSelect={() => {}} />);
    const c = cells("REQ-1");
    for (const i of [1, 5]) {
      expect(c[i].getAttribute("data-state")).toBe("error");
      expect(c[i].textContent).toContain("report down");
      expect(c[i].textContent).not.toBe("0");
    }
    expect(c[2].textContent).toBe("0");
  });
});

describe("CON-208 status wording names tested and defines tested and confirmed", () => {
  it.each(["dashReviewedTip", "metricsCoverageTip", "graphOnlyUncoveredTip"])("%s", (key) => {
    const tip = uiText(key);
    expect(tip).toContain("tested");
    expect(tip).toContain("Tested means acceptance criteria passed");
    expect(tip).toContain("confirmed means seen working live");
  });
});
