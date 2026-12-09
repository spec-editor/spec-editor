// @vitest-environment jsdom
/** @implements REQ-192, WID-116, CON-119, CON-162 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { uiText } from "@/config/uiPresentation";
import { TraceReport } from "../TraceReport";
import type { ElementSummary } from "@/graph/types";

const { mcp } = vi.hoisted(() => ({ mcp: { callToolJson: vi.fn() } }));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));

const elements: ElementSummary[] = [
  { id: "P", aspect: "modules", element_type: "module", title: "Parent", status: "confirmed", parent: null, children: ["C", "D"], relationships: {}, derived_from: [], tags: [] },
  { id: "C", aspect: "modules", element_type: "component", title: "Child", status: "confirmed", parent: "P", children: [], relationships: {}, derived_from: [], tags: [] },
  { id: "D", aspect: "modules", element_type: "component", title: "Draft", status: "draft", parent: "P", children: [], relationships: {}, derived_from: [], tags: [] },
];
const attrs = { P: { acceptance: [{ id: "AC-1" }], delivery_state: "coding", updated_at: "2099-01-01" }, C: { changed_at: "2099-01-01" }, D: {} };
let container: HTMLDivElement;
let root: Root;
let fail: boolean;

const cell = (id: string, col: number) => container.querySelector(`[data-element-id="${id}"]`)!.querySelectorAll("td")[col];
const retry = async () => {
  await act(async () => {
    [...container.querySelectorAll("button")].find((b) => b.textContent === "Retry report data")!.click();
  });
};

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  fail = false;
  elements[0].file_modified = new Date(Date.now() - 7200000).toISOString();
  mcp.callToolJson.mockReset();
  mcp.callToolJson.mockImplementation(async (name: string) => {
    if (fail) throw new Error("Fixture offline");
    if (name === "element_attributes") return { attributes: attrs };
    if (name === "journal_query") return { events: [] };
    throw new Error(`Unexpected tool ${name}`);
  });
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.useRealTimers();
});

async function mount() {
  await act(async () => root.render(<TraceReport elements={elements} selectedId={null} onSelect={() => {}} />));
}

describe("Report reads and rendering", () => {
  it("loads criteria, uses file_modified for Age without journal reads, and counts every visible row", async () => {
    await mount();
    expect(mcp.callToolJson).toHaveBeenCalledWith("element_attributes", { element_ids: ["C", "D", "P"] });
    const journalCalls = mcp.callToolJson.mock.calls.filter(([name]) => name === "journal_query");
    for (const [, args] of journalCalls) {
      expect(args ?? {}).not.toHaveProperty("element");
      expect(args ?? {}).not.toHaveProperty("elements");
      expect((args as { kinds?: string[] } | undefined)?.kinds ?? []).not.toContain("element/changed");
    }
    expect(container.querySelectorAll('[data-testid="trace-report-row"]')).toHaveLength(3);
    expect(cell("P", 2).textContent).toBe("coding");
    expect(cell("P", 5).textContent).toBe("1/1");
    expect(cell("C", 5).textContent).toBe("No acceptance criteria");
    expect(cell("P", 8).textContent).toBe("2h");
    expect(cell("C", 8).textContent).toBe("No recorded change time");
    expect(container.querySelector('[data-group-key="modules"]')!.textContent).toContain("3 elements · 67% released");

    await act(async () => {
      const select = container.querySelector('select[aria-label="Status"]') as HTMLSelectElement;
      select.value = "confirmed";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(container.querySelectorAll('[data-testid="trace-report-row"]')).toHaveLength(2);
    expect(container.querySelector('[data-testid="report-chip"]')!.textContent).toContain("status: confirmed");
    expect(container.querySelector('[data-group-key="modules"]')!.textContent).toContain("2 elements · 100% released");
  });

  it("shows Tested as passed for a row counted in % released by delivery state", async () => {
    mcp.callToolJson.mockResolvedValue({ attributes: { ...attrs, D: { acceptance: [{ id: "AC-1" }, { id: "AC-2" }], delivery_state: "released" } } });
    await mount();
    expect(cell("D", 5).textContent).toBe("2/2");
    expect(container.querySelector('[data-group-key="modules"]')!.textContent).toContain("3 elements · 100% released");
  });

  it("trace report tested counts as passed", async () => {
    const tested = elements.map((e) => (e.id === "D" ? { ...e, status: "tested" } : e));
    mcp.callToolJson.mockResolvedValue({ attributes: { ...attrs, D: { acceptance: [{ id: "AC-1" }, { id: "AC-2" }] } } });
    await act(async () => root.render(<TraceReport elements={tested} selectedId={null} onSelect={() => {}} />));
    expect(cell("D", 5).textContent).toBe("2/2");
    // tested is not confirmed live: still excluded from % released (P and C only).
    expect(container.querySelector('[data-group-key="modules"]')!.textContent).toContain("3 elements · 67% released");
  });

  it("trace report status filter tested is its own entry", async () => {
    const tested = elements.map((e) => (e.id === "D" ? { ...e, status: "tested" } : e));
    await act(async () => root.render(<TraceReport elements={tested} selectedId={null} onSelect={() => {}} />));
    const select = container.querySelector('select[aria-label="Status"]') as HTMLSelectElement;
    expect([...select.options].map((o) => o.value)).toEqual(expect.arrayContaining(["confirmed", "tested"]));
    await act(async () => {
      select.value = "tested";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    const rows = container.querySelectorAll('[data-testid="trace-report-row"]');
    expect(rows).toHaveLength(1);
    expect(rows[0].getAttribute("data-element-id")).toBe("D");
  });

  // @implements CON-162
  it("observed share summary and unobserved filter", async () => {
    const mixed: ElementSummary[] = [
      ...elements,
      { id: "T1", aspect: "modules", element_type: "component", title: "Tested one", status: "tested", parent: "P", children: [], relationships: {}, derived_from: [], tags: [] },
      { id: "T2", aspect: "modules", element_type: "component", title: "Tested two", status: "tested", parent: "P", children: [], relationships: {}, derived_from: [], tags: [] },
    ];
    mcp.callToolJson.mockImplementation(async (name: string) => {
      if (name === "element_attributes") {
        return { attributes: { ...attrs, T1: { acceptance: [{ id: "AC-1" }] }, T2: { acceptance: [{ id: "AC-1" }] } } };
      }
      if (name === "journal_query") {
        return {
          events: [
            {
              ts: "2026-12-05T03:39:47.979Z",
              kind: "delivery/observed-share-per-day",
              payload: { value: 0.5, observed: 2, observable: 4, tested: 10 },
            },
          ],
        };
      }
      throw new Error(`Unexpected tool ${name}`);
    });
    await act(async () => root.render(<TraceReport elements={mixed} selectedId={null} onSelect={() => {}} />));

    expect(mcp.callToolJson).toHaveBeenCalledWith("journal_query", {
      kinds: ["delivery/observed-share-per-day"],
      order: "desc",
      limit: 1,
    });
    const observedBtn = container.querySelector('[data-testid="report-summary-observed"]') as HTMLButtonElement;
    expect(observedBtn).not.toBeNull();
    expect(observedBtn.textContent).toBe("50% observed live (2/4 observable, 10 tested)");
    expect(container.querySelectorAll('[data-testid="trace-report-row"]')).toHaveLength(5);
    expect(container.querySelectorAll('[data-testid="report-chip"]')).toHaveLength(0);

    await act(async () => { observedBtn.click(); });

    const filteredRows = [...container.querySelectorAll('[data-testid="trace-report-row"]')]
      .map((r) => r.getAttribute("data-element-id"));
    expect(filteredRows).toEqual(["T1", "T2"]);
    const chip = container.querySelector('[data-testid="report-chip"][data-chip="onlyUnobservedTested"]');
    expect(chip).not.toBeNull();
    expect(chip!.textContent).toContain("live signal unobserved");

    await act(async () => { (chip!.querySelector("button") as HTMLButtonElement).click(); });

    expect(container.querySelectorAll('[data-testid="report-chip"]')).toHaveLength(0);
    expect(container.querySelectorAll('[data-testid="trace-report-row"]')).toHaveLength(5);
  });

  it("explains failed reads and restores values after retry", async () => {
    fail = true;
    await mount();
    expect(cell("P", 5).textContent).toContain("Cannot load criteria: Fixture offline");
    expect(cell("P", 8).textContent).toBe("2h");
    expect(container.querySelector('[data-group-key="modules"]')!.textContent).toContain("Cannot load release state: Fixture offline");
    expect(container.querySelectorAll('input[type="checkbox"]')[1]).toHaveProperty("disabled", true);
    fail = false;
    await retry();
    expect(cell("P", 5).textContent).toBe("1/1");
    expect(cell("P", 8).textContent).toBe("2h");
  });

  it("bounds stalled reads and distinguishes unloaded values from zero", async () => {
    vi.useFakeTimers();
    mcp.callToolJson.mockImplementation(() => new Promise(() => {}));
    await mount();
    expect(container.querySelector('[data-testid="trace-report-bar"]')!.nextElementSibling).toBe(container.querySelector(".report-table"));
    expect(container.querySelectorAll('[data-testid="trace-report-row"]')).toHaveLength(3);
    expect(cell("P", 5).textContent).toBe("Loading criteria…");
    expect(cell("P", 8).textContent).toBe("2h");
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    expect(cell("P", 5).textContent).toContain("Acceptance criteria did not answer within 3 s");
    expect(cell("P", 8).textContent).toBe("2h");
  });

  it("explains a missing file timestamp and a missing attributes record", async () => {
    mcp.callToolJson.mockResolvedValue({ attributes: { P: attrs.P } });
    await mount();
    expect(cell("C", 8).textContent).toBe("No recorded change time");
    expect(cell("C", 5).textContent).toBe("Cannot load criteria: Element attributes missing. Retry report data.");
    expect(cell("C", 2).textContent).toBe("Cannot load delivery: Element attributes missing. Retry report data.");
    expect(cell("P", 2).textContent).toBe("coding");
    expect(container.querySelector('[data-group-key="modules"]')!.textContent).toContain("Cannot load release state: Element attributes missing.");
    expect(container.querySelector('select[aria-label="Delivery"]')).toHaveProperty("disabled", true);
    expect(container.querySelectorAll('input[type="checkbox"]')[1]).toHaveProperty("disabled", true);
  });

  for (const filter of ["Delivery", "Uncovered"]) it(`does not report a fabricated filtered count when ${filter} data fails on retry`, async () => {
    await mount();
    await act(async () => {
      if (filter === "Delivery") {
        const select = container.querySelector('select[aria-label="Delivery"]') as HTMLSelectElement;
        select.value = "coding";
        select.dispatchEvent(new Event("change", { bubbles: true }));
      } else {
        (container.querySelectorAll('input[type="checkbox"]')[1] as HTMLInputElement).click();
      }
    });
    const count = container.querySelector('[data-testid="report-count"]')!;
    expect(count.getAttribute("data-count")).toBe(filter === "Delivery" ? "1" : "2");
    fail = true;
    await retry();
    expect(count.hasAttribute("data-count")).toBe(false);
    expect(count.textContent).toContain(`Cannot apply ${filter === "Delivery" ? "delivery" : "no acceptance criteria"} filter: Fixture offline. Retry report data.`);
    expect(container.querySelectorAll('[data-testid="trace-report-row"]')).toHaveLength(0);
    if (filter === "Delivery") {
      const select = container.querySelector('select[aria-label="Delivery"]') as HTMLSelectElement;
      expect(select.disabled).toBe(true);
      expect(select.value).toBe("coding");
      expect(select.selectedOptions[0].textContent).toBe("coding");
    }
    fail = false;
    await retry();
    expect(count.getAttribute("data-count")).toBe(filter === "Delivery" ? "1" : "2");
    expect(container.querySelectorAll('[data-testid="trace-report-row"]')).toHaveLength(filter === "Delivery" ? 1 : 2);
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
