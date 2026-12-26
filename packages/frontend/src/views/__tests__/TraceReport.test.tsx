// @vitest-environment jsdom
/** @implements REQ-192, WID-116, CON-119, CON-119.load_report_attributes, CON-162, CON-215, CON-216 */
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
  window.sessionStorage.clear();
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

  // @implements CON-119, CON-119.load_report_attributes
  it("large model acceptance criteria fetch", async () => {
    vi.useFakeTimers();
    const twoHoursAgo = new Date(Date.now() - 7_200_000).toISOString();
    const suspectRel = {
      role: "depends_on",
      target: "COM-002",
      suspected: true,
    } as unknown as ElementSummary["relationships"][string][number];

    const largeElements: ElementSummary[] = [
      {
        id: "MOD-001",
        aspect: "modules",
        element_type: "module",
        title: "Core module",
        status: "confirmed",
        parent: null,
        children: ["COM-001", "COM-002"],
        relationships: { depends_on: [suspectRel] },
        derived_from: [],
        tags: [],
        file_modified: twoHoursAgo,
      },
      {
        id: "COM-001",
        aspect: "modules",
        element_type: "component",
        title: "Verified component",
        status: "tested",
        parent: "MOD-001",
        children: [],
        relationships: {},
        derived_from: [],
        tags: [],
        file_modified: twoHoursAgo,
      },
      {
        id: "COM-002",
        aspect: "modules",
        element_type: "component",
        title: "Implementing component",
        status: "reviewed",
        parent: "MOD-001",
        children: [],
        relationships: { implements: [{ role: "implements", target: "COM-001" }] },
        derived_from: [],
        tags: [],
        file_modified: twoHoursAgo,
      },
      {
        id: "SRC-BUG-1",
        aspect: "sources",
        element_type: "source",
        title: "Open defect on COM-001",
        status: "draft",
        parent: null,
        children: [],
        relationships: { violates: [{ role: "violates", target: "COM-001" }] },
        derived_from: [],
        tags: [],
        file_modified: twoHoursAgo,
      },
      ...Array.from({ length: 1_196 }, (_, i) => ({
        id: `REQ-${String(i + 1).padStart(4, "0")}`,
        aspect: "requirements",
        element_type: "requirement",
        title: `Requirement ${i + 1}`,
        status: "confirmed",
        parent: null,
        children: [],
        relationships: {},
        derived_from: [],
        tags: [],
        file_modified: twoHoursAgo,
      })),
    ];

    const largeAttrs: Record<string, Record<string, unknown>> = Object.fromEntries(
      largeElements.map((el) => [el.id, { acceptance: [{ id: "AC-1" }], delivery_state: "released" }]),
    );
    largeAttrs["MOD-001"] = { acceptance: [{ id: "AC-1" }, { id: "AC-2" }], delivery_state: "released" };
    largeAttrs["COM-001"] = { acceptance: [{ id: "AC-1" }, { id: "AC-2" }], delivery_state: "verifying" };
    largeAttrs["COM-002"] = { acceptance: [{ id: "AC-1" }], delivery_state: "coding" };
    largeAttrs["SRC-BUG-1"] = { delivery_state: "draft" };

    mcp.callToolJson.mockImplementation((name: string) => {
      if (name === "element_attributes") {
        return new Promise((resolve) => {
          setTimeout(() => resolve({ attributes: largeAttrs }), 4_500);
        });
      }
      if (name === "journal_query") {
        return Promise.resolve({ events: [] });
      }
      if (name === "duplication_report") {
        return new Promise((resolve) => {
          setTimeout(
            () =>
              resolve({
                project: { copy_share: 0.08, copied_lines: 16, total_lines: 200, multi_place_rule_count: 1, conflict_count: 0 },
                modules: [
                  { module_id: "MOD-001", title: "Core module", copy_share: 0.08, copied_lines: 16, total_lines: 200, multi_place_rule_count: 1, conflict_count: 0 },
                ],
                groups: [
                  {
                    id: "DUP-1",
                    kind: "code_block",
                    title: "Sample shared helper",
                    conflict: false,
                    conflict_status: "consistent",
                    elements: ["COM-001"],
                    code_places: [
                      { path: "src/sample/a.ts", start_line: 1, end_line: 12 },
                      { path: "src/sample/b.ts", start_line: 4, end_line: 15 },
                    ],
                  },
                ],
              }),
            4_500,
          );
        });
      }
      return Promise.reject(new Error(`Unexpected tool ${name}`));
    });

    await act(async () => root.render(<TraceReport elements={largeElements} selectedId={null} onSelect={() => {}} />));

    const headers = [...container.querySelectorAll('table[data-spec-id="CON-119"] thead th')].map((th) => th.textContent?.trim());
    expect(headers).toEqual([
      "Element",
      "Status",
      "Delivery",
      "Open defects",
      "Implemented by",
      "Tested",
      "Suspect links",
      "Stale paths",
      "Age",
    ]);

    // Past the 3 s small-model deadline: large-model fetch stays in loading state instead of timing out.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3_500);
    });
    expect(cell("COM-001", 2).textContent).toBe("Loading delivery…");
    expect(cell("COM-001", 5).textContent).toBe("Loading criteria…");

    // Finish element_attributes (at 4.5 s) and then duplication_report (4.5 s after attributes settle).
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_500);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000);
    });

    // Every CON-119 column renders in order without timeout errors.
    expect(cell("COM-001", 1).textContent).toBe("tested");
    expect(cell("COM-001", 2).textContent).toBe("verifying");
    expect(cell("COM-001", 3).textContent).toBe("1");
    expect(cell("COM-001", 3).getAttribute("title")).toContain("SRC-BUG-1");
    expect(cell("COM-001", 4).textContent).toBe("1");
    expect(cell("COM-001", 5).textContent).toBe("2/2");
    expect(cell("COM-001", 6).textContent).toBe("0");
    expect(cell("COM-001", 7).textContent).toBe("0");
    expect(cell("COM-001", 8).textContent).toBe("2h");

    expect(cell("MOD-001", 2).textContent).toBe("released");
    expect(cell("MOD-001", 6).textContent).toBe("1");

    // Release state, filters, and CON-215 duplication summary are unblocked.
    // In modules group (MOD-001 released, COM-001 tested/verifying, COM-002 reviewed/coding): 1 of 3 is live-confirmed/released (33%).
    expect(container.querySelector('[data-group-key="modules"]')!.textContent).toContain("3 elements · 33% released · 1 open defects");
    expect(container.querySelector('[data-testid="report-summary-released"]')).not.toBeNull();
    expect((container.querySelector('select[aria-label="Delivery"]') as HTMLSelectElement).disabled).toBe(false);
    expect((container.querySelectorAll('input[type="checkbox"]')[1] as HTMLInputElement).disabled).toBe(false);

    const dupSection = container.querySelector('[data-testid="duplication-metrics"]');
    expect(dupSection).not.toBeNull();
    expect(dupSection!.getAttribute("data-spec-id")).toBe("CON-215");
    expect(container.querySelector('[data-testid="duplication-project-copy-share"]')!.textContent).toBe("8% copy share");
    expect(container.querySelector('[data-testid="duplication-text-report"]')!.textContent).toContain("[DUP-1] Sample shared helper");

    const journalCalls = mcp.callToolJson.mock.calls.filter(([name]) => name === "journal_query");
    for (const [, args] of journalCalls) {
      expect(args ?? {}).not.toHaveProperty("element");
      expect(args ?? {}).not.toHaveProperty("elements");
    }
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

  // @implements CON-215
  it("duplication metrics and text report", async () => {
    const withModules: ElementSummary[] = [
      ...elements,
      { id: "M2", aspect: "modules", element_type: "module", title: "Secondary", status: "confirmed", parent: null, children: [], relationships: {}, derived_from: [], tags: [] },
    ];
    mcp.callToolJson.mockImplementation(async (name: string) => {
      if (name === "element_attributes") return { attributes: { ...attrs, M2: {} } };
      if (name === "journal_query") return { events: [] };
      if (name === "duplication_report") {
        return {
          project: { copy_share: 0.125, copied_lines: 25, total_lines: 200, multi_place_rule_count: 2, conflict_count: 1 },
          modules: [
            { module_id: "P", title: "Parent", copy_share: 0.2, copied_lines: 25, total_lines: 125, multi_place_rule_count: 2, conflict_count: 1 },
            { module_id: "M2", title: "Secondary", copy_share: 0, copied_lines: 0, total_lines: 75, multi_place_rule_count: 0, conflict_count: 0 },
          ],
          groups: [
            {
              id: "DUP-1",
              kind: "code_block",
              title: "Copied discount calculation",
              conflict: true,
              conflict_status: "conflict",
              elements: ["C", "D"],
              code_places: [
                { path: "src/billing/a.py", start_line: 10, end_line: 22 },
                { path: "src/billing/b.py", start_line: 14, end_line: 26 },
              ],
            },
            {
              id: "DUP-2",
              kind: "model_rule",
              title: "Duplicate tax rounding rule",
              conflict: false,
              conflict_status: "consistent",
              elements: ["C"],
              code_places: [{ path: "src/billing/tax.py", start_line: 5, end_line: 15 }],
            },
          ],
        };
      }
      throw new Error(`Unexpected tool ${name}`);
    });

    await act(async () => root.render(<TraceReport elements={withModules} selectedId={null} onSelect={() => {}} />));

    expect(mcp.callToolJson).toHaveBeenCalledWith("duplication_report", {});
    const section = container.querySelector('[data-testid="duplication-metrics"]');
    expect(section).not.toBeNull();
    expect(section!.getAttribute("data-spec-id")).toBe("CON-215");

    expect(container.querySelector('[data-testid="duplication-project-copy-share"]')!.textContent).toBe("12.5% copy share");
    expect(container.querySelector('[data-testid="duplication-project-rules"]')!.textContent).toBe("2 multi-place rules");
    expect(container.querySelector('[data-testid="duplication-project-conflicts"]')!.textContent).toBe("1 conflicts");

    const modP = container.querySelector('[data-testid="duplication-module-row"][data-module-id="P"]')!;
    expect([...modP.querySelectorAll("td")].map((td) => td.textContent)).toEqual(["P · Parent", "20%", "2", "1"]);
    const modM2 = container.querySelector('[data-testid="duplication-module-row"][data-module-id="M2"]')!;
    expect([...modM2.querySelectorAll("td")].map((td) => td.textContent)).toEqual(["M2 · Secondary", "0%", "0", "0"]);

    const textReport = container.querySelector('[data-testid="duplication-text-report"]')!.textContent!;
    expect(textReport).toContain("Project: 12.5% copy share (25/200 lines) · 2 multi-place rules · 1 conflicts");
    expect(textReport).toContain("P (Parent): 20% copy share · 2 multi-place rules · 1 conflicts");
    expect(textReport).toContain("M2 (Secondary): 0% copy share · 0 multi-place rules · 0 conflicts");
    expect(textReport).toContain("[DUP-1] Copied discount calculation | kind: code_block | status: conflict | elements: C, D | places: src/billing/a.py:10-22, src/billing/b.py:14-26");
    expect(textReport).toContain("[DUP-2] Duplicate tax rounding rule | kind: model_rule | status: consistent | elements: C | places: src/billing/tax.py:5-15");
  });

  // @implements CON-216, CON-216.render_imported_requirement_proof
  it("openspec imported requirement code link and check status", async () => {
    const imported: ElementSummary[] = [
      {
        id: "MOD-101",
        aspect: "modules",
        element_type: "module",
        title: "auth",
        status: "draft",
        parent: null,
        children: ["COM-101", "COM-102", "COM-103"],
        relationships: {},
        derived_from: [],
        tags: [],
      },
      {
        id: "COM-101",
        aspect: "modules",
        element_type: "component",
        title: "User login",
        status: "draft",
        parent: "MOD-101",
        children: [],
        relationships: {},
        derived_from: [],
        tags: [],
      },
      {
        id: "COM-102",
        aspect: "modules",
        element_type: "component",
        title: "Session refresh",
        status: "tested",
        parent: "MOD-101",
        children: [],
        relationships: {},
        derived_from: [],
        tags: [],
      },
      {
        id: "COM-103",
        aspect: "modules",
        element_type: "component",
        title: "Password reset",
        status: "confirmed",
        parent: "MOD-101",
        children: [],
        relationships: {},
        derived_from: [],
        tags: [],
      },
      {
        id: "COM-201",
        aspect: "modules",
        element_type: "component",
        title: "Session handler implementation",
        status: "tested",
        parent: null,
        children: [],
        relationships: { implements: [{ role: "implements", target: "COM-102" }] },
        derived_from: [],
        tags: [],
      },
    ];
    const importedAttrs: Record<string, Record<string, unknown>> = {
      "MOD-101": {},
      "COM-101": {
        acceptance: [
          { id: "AC-1", title: "Valid credentials", expected: "WHEN valid THEN login succeeds", source: "openspec/specs/auth/spec.md:14" },
          { id: "AC-2", title: "Invalid password", expected: "WHEN invalid THEN login rejected", source: "openspec/specs/auth/spec.md:20" },
        ],
      },
      "COM-102": {
        acceptance: [
          { id: "AC-1", title: "Valid refresh token", expected: "WHEN refresh token valid THEN new token issued", source: "openspec/specs/auth/spec.md:30" },
          { id: "AC-2", title: "Expired refresh token", expected: "WHEN expired THEN rejected", source: "openspec/specs/auth/spec.md:36" },
        ],
      },
      "COM-103": {
        acceptance: [
          { id: "AC-1", title: "Reset link sent", expected: "WHEN requested THEN reset token emailed", source: "openspec/specs/auth/spec.md:45" },
        ],
        code_locations: ["src/auth/reset.py:18", "src/auth/tokens.py:42"],
      },
      "COM-201": {},
    };
    mcp.callToolJson.mockImplementation(async (name: string) => {
      if (name === "element_attributes") return { attributes: importedAttrs };
      if (name === "journal_query") return { events: [] };
      throw new Error(`Unexpected tool ${name}`);
    });

    await act(async () => root.render(<TraceReport elements={imported} selectedId={null} onSelect={() => {}} />));

    // Imported draft requirement: stated only — zero code links and pending criteria.
    expect(cell("COM-101", 1).textContent).toBe("draft");
    expect(cell("COM-101", 4).textContent).toBe("0");
    expect(cell("COM-101", 4).getAttribute("data-spec-id")).toBe("CON-216");
    expect(cell("COM-101", 4).getAttribute("data-proof-linked")).toBe("false");
    expect(cell("COM-101", 5).textContent).toBe("2 criteria; confirmation pending");
    expect(cell("COM-101", 5).getAttribute("data-proof-check")).toBe("pending");

    // Code-linked (via implements relationship) and tested requirement: shows linked count and passed criteria.
    expect(cell("COM-102", 1).textContent).toBe("tested");
    expect(cell("COM-102", 4).textContent).toBe("1");
    expect(cell("COM-102", 4).getAttribute("data-proof-linked")).toBe("true");
    expect(cell("COM-102", 5).textContent).toBe("2/2");
    expect(cell("COM-102", 5).getAttribute("data-proof-check")).toBe("passed");

    // Code-linked (via code_locations) and confirmed requirement: shows linked count and passed criteria.
    expect(cell("COM-103", 1).textContent).toBe("confirmed");
    expect(cell("COM-103", 4).textContent).toBe("2");
    expect(cell("COM-103", 4).getAttribute("data-proof-linked")).toBe("true");
    expect(cell("COM-103", 5).textContent).toBe("1/1");
    expect(cell("COM-103", 5).getAttribute("data-proof-check")).toBe("passed");

    // Capability parent with no criteria and no code links.
    expect(cell("MOD-101", 4).textContent).toBe("0");
    expect(cell("MOD-101", 4).getAttribute("data-proof-linked")).toBe("false");
    expect(cell("MOD-101", 5).textContent).toBe("No acceptance criteria");
    expect(cell("MOD-101", 5).getAttribute("data-proof-check")).toBe("none");

    // CON-216 proof controls sit inside the WID-116 TraceReport container.
    const proofCells = [...container.querySelectorAll('[data-spec-id="CON-216"]')];
    expect(proofCells).toHaveLength(5);
    for (const node of proofCells) {
      expect(node.closest('[data-spec-id="WID-116"]')).not.toBeNull();
    }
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
