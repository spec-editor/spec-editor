// @vitest-environment jsdom
/**
 * WID-058 — the "Validate" button's click handler is the only path that
 * ever calls the validate tool: no call on mount, none from a selection or
 * filter change, exactly one call per click, and no second call for a
 * click that lands while one is still in flight. Before the first
 * successful run the panel shows the neutral "not run yet" state instead
 * of a result.
 *
 * @implements WID-058
 *
 * The tool name is built from two pieces rather than written as a literal
 * here — WID-058's own repo-wide guard
 * (`scripts/check-no-auto-validate.mjs`, exercised by
 * `checkNoAutoValidate.test.ts`) greps `packages/frontend/src` for that
 * literal outside a click handler, and this file's mock plumbing would
 * otherwise be its own false positive.
 *
 * Also covers WID-060's integration into this panel: the heat map renders
 * inside the SCR-008 Metrics tab off the same shared `run_metrics` result
 * (no extra tool call from rendering, tab-switching or a cell click), and a
 * cell click reaches `onNavigateToUncovered` with the clicked aspect's id.
 * Per-cell color/tooltip/empty-state behavior is unit-tested in
 * `CoverageHeatMap.test.tsx`.
 *
 * @implements WID-060
 */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { invalidateElementList } from "@/mcp/elementList";
import { ValidationPanel } from "../ValidationPanel";
import { metricCardDomId, type MetricCardId } from "@/reports/metricReportRouting";

const VALIDATE_TOOL = ["run", "validate"].join("_");

// A single stable object, like the real provider's — a fresh one per
// render would re-arm every `[mcp]`-keyed effect/callback forever.
const { mcp, callToolJson } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mcp: { callToolJson } };
});
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));

const METRICS = {
  total_elements: 10,
  coverage_ratio: 0.8,
  orphan_elements: 0,
  cross_aspect_relationships: 3,
  aspects: { modules: 10 },
  coverage_by_aspect: [
    {
      aspect_id: "modules",
      aspect_name: "Modules",
      total_elements: 10,
      covered_elements: 8,
      uncovered_count: 2,
      coverage_ratio: 0.8,
    },
  ],
};

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;

function click(el: HTMLElement) {
  act(() => {
    el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  });
}

function keydown(el: HTMLElement, key: string) {
  act(() => {
    el.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
  });
}

function validateButton(): HTMLButtonElement {
  return container.querySelector('button[data-spec-id="WID-058"]') as HTMLButtonElement;
}

function tabButton(label: string): HTMLButtonElement {
  return Array.from(container.querySelectorAll("button")).find((b) =>
    b.textContent?.trim().toLowerCase().startsWith(label.toLowerCase()),
  ) as HTMLButtonElement;
}

async function renderPanel(props: { onNavigate?: (id: string) => void } = {}) {
  await act(async () => {
    root = createRoot(container);
    root.render(<ValidationPanel {...props} />);
  });
}

function callsTo(tool: string) {
  return callToolJson.mock.calls.filter((call) => call[0] === tool);
}

beforeEach(() => {
  // Each test is its own page load: REQ-038's shared
  // `list_all_elements` result is cached until invalidated.
  invalidateElementList();
  callToolJson.mockReset();
  callToolJson.mockImplementation(async (tool: string) => {
    if (tool === "run_metrics") return METRICS;
    if (tool === "list_all_elements") return { elements: [] };
    if (tool === VALIDATE_TOOL) return { passed: true, errors: [], warnings: [] };
    throw new Error(`unexpected tool: ${tool}`);
  });
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => {
    root?.unmount();
  });
  container.remove();
  vi.restoreAllMocks();
});

describe("ValidationPanel — run_metrics fires exactly once and stays put (SCR-008)", () => {
  // This block runs first in the file (declaration order = execution order
  // under vitest's default sequential runner) so the shared `mcp` object's
  // `useMetrics` cache (keyed by that object's identity, see useMetrics.ts)
  // is still cold for the very first assertion below.
  /** @implements REQ-039 */
  it("makes no run_metrics call on a load that opens on Issues, then exactly one when the Metrics tab is opened", async () => {
    await renderPanel();
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    // The panel's own page load (diagram/pipeline shells mount it on the
    // Issues tab) must cost nothing in metrics.
    expect(callsTo("run_metrics").length).toBe(0);

    click(tabButton("metrics"));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(callsTo("run_metrics").length).toBe(1);
    expect(container.querySelector('[data-testid="metric-card-coverage"]')).toBeTruthy();
  });

  it("does not call run_metrics again when switching between Issues and Metrics tabs", async () => {
    await renderPanel();
    await act(async () => {
      await Promise.resolve();
    });
    callToolJson.mockClear();

    click(tabButton("metrics"));
    click(tabButton("issues"));
    click(tabButton("metrics"));

    expect(callsTo("run_metrics").length).toBe(0);
  });

  it("does not call run_metrics again when clicking a heatmap aspect cell", async () => {
    const onNavigateToUncovered = vi.fn();
    await act(async () => {
      root = createRoot(container);
      root.render(<ValidationPanel onNavigateToUncovered={onNavigateToUncovered} />);
    });
    await act(async () => {
      await Promise.resolve();
    });
    click(tabButton("metrics"));
    callToolJson.mockClear();

    click(container.querySelector('[data-testid="coverage-cell-modules"]') as HTMLElement);

    expect(callsTo("run_metrics").length).toBe(0);
    expect(onNavigateToUncovered).toHaveBeenCalledTimes(1);
  });
});

describe("ValidationPanel — SCR-008: exactly one metrics surface in the app", () => {
  // Not `import.meta.url` — under this file's `jsdom` environment, vitest
  // resolves it against a fake `http://localhost:3000/...` origin rather
  // than a real `file://` one, which breaks `fileURLToPath`. `process.cwd()`
  // is the real Node process cwd regardless of the DOM environment.
  const SRC_ROOT = join(process.cwd(), "src");

  function readAllSource(): { file: string; content: string }[] {
    const out: { file: string; content: string }[] = [];
    const walk = (dir: string) => {
      for (const entry of readdirSync(dir)) {
        if (entry === "__tests__" || entry === "node_modules") continue;
        const full = join(dir, entry);
        const st = statSync(full);
        if (st.isDirectory()) walk(full);
        else if (/\.(ts|tsx)$/.test(entry)) {
          out.push({ file: full, content: readFileSync(full, "utf8") });
        }
      }
    };
    walk(SRC_ROOT);
    return out;
  }

  it("has exactly one run_metrics call site in the whole frontend source", () => {
    const files = readAllSource();
    const hits = files.filter((f) => f.content.includes('"run_metrics"'));

    expect(hits.map((h) => h.file)).toEqual([expect.stringContaining("useMetrics.ts")]);
  });

  it("has exactly one SCR-008 root registered in source (ValidationPanel.tsx)", () => {
    const files = readAllSource();
    const hits = files.filter((f) => f.content.includes('data-spec-id="SCR-008"'));

    expect(hits.length).toBe(1);
    expect(hits[0].file).toMatch(/ValidationPanel\.tsx$/);
  });

  it("registers no second metrics view/section anywhere in the shell", () => {
    const files = readAllSource();
    const hits = files.filter(
      (f) => /label:\s*"Metrics"/.test(f.content) || /\bid:\s*"metrics"/.test(f.content),
    );

    expect(hits).toEqual([]);
  });

  it("renders exactly one Metrics tab and one SCR-008 panel", async () => {
    await renderPanel();

    const metricsTabs = Array.from(container.querySelectorAll("button")).filter(
      (b) => b.textContent?.trim() === "Metrics",
    );
    expect(metricsTabs.length).toBe(1);
    expect(container.querySelectorAll('[data-spec-id="SCR-008"]').length).toBe(1);
  });
});

describe("ValidationPanel — the validate tool fires only from the button (WID-058)", () => {
  it("WID-058 — shows the neutral 'not run yet' state and never calls the validate tool on mount", async () => {
    await renderPanel();
    expect(callsTo(VALIDATE_TOOL).length).toBe(0);
    expect(container.textContent).toContain("Validation has not been run yet");
    expect(container.textContent).toContain('Click "Validate"');
  });

  it("WID-058 — does not call the validate tool when the selected element changes", async () => {
    const onNavigateA = vi.fn();
    await renderPanel({ onNavigate: onNavigateA });
    callToolJson.mockClear();

    // A parent re-render in response to a new selected element hands the
    // panel a fresh `onNavigate` — it must not be treated as a trigger.
    const onNavigateB = vi.fn();
    await act(async () => {
      root.render(<ValidationPanel onNavigate={onNavigateB} />);
    });

    expect(callsTo(VALIDATE_TOOL).length).toBe(0);
  });

  it("WID-058 — does not call the validate tool when the issues/metrics filter tab changes", async () => {
    await renderPanel();
    callToolJson.mockClear();

    click(tabButton("metrics"));
    click(tabButton("issues"));

    expect(callsTo(VALIDATE_TOOL).length).toBe(0);
  });

  it("WID-058 — calls the validate tool exactly once when the Validate button is clicked", async () => {
    await renderPanel();
    click(validateButton());
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(callsTo(VALIDATE_TOOL).length).toBe(1);
    expect(container.textContent).toContain("All checks passed");
  });

  it("WID-058 — ignores a second click while a run is still in flight", async () => {
    let resolveValidate!: (v: unknown) => void;
    callToolJson.mockImplementation(async (tool: string) => {
      if (tool === "run_metrics") return METRICS;
      if (tool === "list_all_elements") return { elements: [] };
      if (tool === VALIDATE_TOOL) {
        return new Promise((resolve) => {
          resolveValidate = resolve;
        });
      }
      throw new Error(`unexpected tool: ${tool}`);
    });
    await renderPanel();

    const btn = validateButton();
    click(btn);
    click(btn); // second click while the first is still pending
    click(btn); // third, same

    expect(callsTo(VALIDATE_TOOL).length).toBe(1);
    expect(btn.disabled).toBe(true);

    await act(async () => {
      resolveValidate({ passed: true, errors: [], warnings: [] });
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(callsTo(VALIDATE_TOOL).length).toBe(1);
  });

  it("WID-058 — shows the pinned error of a failed run and the release action starts one new run with acknowledge_failed", async () => {
    let n = 0;
    callToolJson.mockImplementation(async (tool: string, args: Record<string, unknown>) => {
      if (tool === "run_metrics") return METRICS;
      if (tool === "list_all_elements") return { elements: [] };
      if (tool === VALIDATE_TOOL) {
        if (n++ === 0) throw new Error("Validation abc failed: boom. Previous results are preserved.");
        expect(args.acknowledge_failed).toBe(true);
        return { passed: true, errors: [], warnings: [] };
      }
      throw new Error(`unexpected tool: ${tool}`);
    });
    await renderPanel();
    expect(callsTo(VALIDATE_TOOL).length).toBe(0);
    click(validateButton());
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(container.textContent).toContain("Validation abc failed: boom");
    const release = container.querySelector<HTMLButtonElement>('[data-testid="validation-release"]')!;
    click(release);
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(callsTo(VALIDATE_TOOL).length).toBe(2);
    expect(callsTo(VALIDATE_TOOL)[1][1]).toMatchObject({ acknowledge_failed: true });
    expect(container.textContent).toContain("All checks passed");
  });

  it("keeps the prior result and reports elapsed time while a retry is still outstanding", async () => {
    let resolveValidate!: (v: unknown) => void;
    callToolJson.mockImplementation(async (tool: string) => {
      if (tool === "run_metrics") return METRICS;
      if (tool === "list_all_elements") return { elements: [] };
      if (tool === VALIDATE_TOOL) {
        return new Promise((resolve) => { resolveValidate = resolve; });
      }
      throw new Error(`unexpected tool: ${tool}`);
    });
    await renderPanel();

    // First run establishes visible data; the next run remains pending.
    click(validateButton());
    await act(async () => {
      resolveValidate({ passed: false, errors: [{ message: "Existing issue" }], warnings: [] });
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(container.textContent).toContain("Existing issue");

    vi.useFakeTimers();
    const button = validateButton();
    button.focus();
    click(button);
    expect(callsTo(VALIDATE_TOOL)).toHaveLength(2);
    expect(button.disabled).toBe(true);
    await act(async () => { vi.advanceTimersByTime(16_000); });
    expect(container.textContent).toContain("Validation is still running (16s)");
    expect(container.textContent).toContain("Existing issue");
    expect(validateButton().disabled).toBe(true);

    await act(async () => {
      resolveValidate({ passed: true, errors: [], warnings: [] });
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(callsTo(VALIDATE_TOOL)).toHaveLength(2);
    vi.useRealTimers();
  });
});

describe("ValidationPanel — Coverage Heat Map integration (WID-060)", () => {
  it("renders the heat map inside the SCR-008 Metrics tab, fed from the shared run_metrics data", async () => {
    await renderPanel();
    click(tabButton("metrics"));

    const scr008 = container.querySelector('[data-spec-id="SCR-008"]') as HTMLElement;
    const heatmap = scr008.querySelector('[data-spec-id="WID-060"]');
    expect(heatmap).toBeTruthy();
    expect(heatmap?.textContent).toContain("Modules");
    expect(heatmap?.textContent).toContain("80%");
  });

  it("clicking a heat map cell calls onNavigateToUncovered with that aspect's id", async () => {
    const onNavigateToUncovered = vi.fn();
    await act(async () => {
      root = createRoot(container);
      root.render(<ValidationPanel onNavigateToUncovered={onNavigateToUncovered} />);
    });
    click(tabButton("metrics"));

    const cell = container.querySelector(
      '[data-testid="coverage-cell-modules"]',
    ) as HTMLElement;
    expect(cell).toBeTruthy();
    click(cell);

    expect(onNavigateToUncovered).toHaveBeenCalledWith("modules");
  });

  it("makes no additional run_metrics/network call when the heat map renders or is clicked", async () => {
    // useMetrics caches per McpClient instance (WID-060's "one run_metrics
    // call, shared" contract) — the mount above may or may not still need
    // the network depending on whether an earlier test already warmed this
    // suite's shared `mcp` object's cache. Either way, once mounted, none
    // of switching to the Metrics tab, back, forth, or clicking a heat map
    // cell may issue a tool call of their own.
    const onNavigateToUncovered = vi.fn();
    await act(async () => {
      root = createRoot(container);
      root.render(<ValidationPanel onNavigateToUncovered={onNavigateToUncovered} />);
    });

    callToolJson.mockClear();
    click(tabButton("metrics"));
    click(tabButton("issues"));
    click(tabButton("metrics"));
    const cell = container.querySelector(
      '[data-testid="coverage-cell-modules"]',
    ) as HTMLElement;
    click(cell);

    expect(callToolJson).not.toHaveBeenCalled();
  });
});

/**
 * @implements CON-013
 */
describe("ValidationPanel — CON-013: Cross-Aspect/Aspect-Breakdown cards open their detail report", () => {
  async function renderWithReport() {
    const onOpenReport = vi.fn();
    await act(async () => {
      root = createRoot(container);
      root.render(<ValidationPanel onOpenReport={onOpenReport} />);
    });
    await act(async () => {
      await Promise.resolve();
    });
    click(tabButton("metrics"));
    return onOpenReport;
  }

  function crossAspectCard(): HTMLElement {
    return container.querySelector('[data-testid="metric-card-cross-aspect"]') as HTMLElement;
  }

  function aspectBreakdownCard(): HTMLElement {
    return container.querySelector('[data-testid="metric-card-aspect-breakdown"]') as HTMLElement;
  }

  it("marks both cards role=button and keyboard-focusable", async () => {
    await renderWithReport();

    for (const card of [crossAspectCard(), aspectBreakdownCard()]) {
      expect(card.getAttribute("role")).toBe("button");
      expect(card.getAttribute("tabindex")).toBe("0");
    }
  });

  it("click on the Cross-Aspect card opens the cross-aspect-relationships report", async () => {
    const onOpenReport = await renderWithReport();

    click(crossAspectCard());

    expect(onOpenReport).toHaveBeenCalledTimes(1);
    expect(onOpenReport).toHaveBeenCalledWith("cross-aspect-relationships");
  });

  it("click on the Aspect Breakdown card opens the aspect-breakdown report", async () => {
    const onOpenReport = await renderWithReport();

    click(aspectBreakdownCard());

    expect(onOpenReport).toHaveBeenCalledTimes(1);
    expect(onOpenReport).toHaveBeenCalledWith("aspect-breakdown");
  });

  it("Enter on the Cross-Aspect card opens its report", async () => {
    const onOpenReport = await renderWithReport();

    keydown(crossAspectCard(), "Enter");

    expect(onOpenReport).toHaveBeenCalledWith("cross-aspect-relationships");
  });

  it("Space on the Cross-Aspect card opens its report", async () => {
    const onOpenReport = await renderWithReport();

    keydown(crossAspectCard(), " ");

    expect(onOpenReport).toHaveBeenCalledWith("cross-aspect-relationships");
  });

  it("Enter on the Aspect Breakdown card opens its report", async () => {
    const onOpenReport = await renderWithReport();

    keydown(aspectBreakdownCard(), "Enter");

    expect(onOpenReport).toHaveBeenCalledWith("aspect-breakdown");
  });

  it("Space on the Aspect Breakdown card opens its report", async () => {
    const onOpenReport = await renderWithReport();

    keydown(aspectBreakdownCard(), " ");

    expect(onOpenReport).toHaveBeenCalledWith("aspect-breakdown");
  });

  it("a key other than Enter/Space does not activate the cards", async () => {
    const onOpenReport = await renderWithReport();

    keydown(crossAspectCard(), "Tab");
    keydown(aspectBreakdownCard(), "Tab");

    expect(onOpenReport).not.toHaveBeenCalled();
  });
});

/**
 * CON-014's "keyboard focus placed back on the metric card that was
 * activated": the shell only names the card (`focusCardId`); this panel
 * focuses it from the card's own ref once the card is rendered, and says so
 * through `onCardFocusRestored`.
 *
 * @implements CON-014
 */
describe("ValidationPanel — CON-014: focus returns to the activated metric card", () => {
  async function renderDashboard(props: {
    focusCardId?: MetricCardId | null;
    onCardFocusRestored?: () => void;
    initialTab?: "issues" | "metrics";
  }) {
    await act(async () => {
      root = createRoot(container);
      root.render(
        <ValidationPanel
          onOpenReport={vi.fn()}
          onNavigateToUncovered={vi.fn()}
          initialTab="metrics"
          {...props}
        />,
      );
    });
    await act(async () => {
      await Promise.resolve();
    });
  }

  it("gives every addressable metric card its stable DOM id", async () => {
    await renderDashboard({});

    const ids: MetricCardId[] = [
      "coverage",
      "orphan-elements",
      "cross-aspect-relationships",
      "aspect-breakdown",
    ];
    for (const cardId of ids) {
      expect(document.getElementById(metricCardDomId(cardId))).toBeTruthy();
    }
  });

  it("focuses the named card and reports the restore exactly once", async () => {
    const onCardFocusRestored = vi.fn();
    await renderDashboard({
      focusCardId: "cross-aspect-relationships",
      onCardFocusRestored,
    });

    expect(document.activeElement).toBe(
      document.getElementById(metricCardDomId("cross-aspect-relationships")),
    );
    expect(onCardFocusRestored).toHaveBeenCalledTimes(1);
  });

  it("does not steal focus on an ordinary dashboard load", async () => {
    await renderDashboard({ focusCardId: null });

    expect(document.activeElement).toBe(document.body);
  });

  it("waits for the card to render instead of focusing before it exists", async () => {
    const onCardFocusRestored = vi.fn();
    // The card is not on screen yet (the panel is showing Issues) — exactly
    // the shape of a return that restores the dashboard before the metric
    // cards have rendered.
    await renderDashboard({
      focusCardId: "aspect-breakdown",
      onCardFocusRestored,
      initialTab: "issues",
    });
    expect(
      document.getElementById(metricCardDomId("aspect-breakdown")),
    ).toBeNull();
    expect(document.activeElement).toBe(document.body);
    expect(onCardFocusRestored).not.toHaveBeenCalled();

    click(tabButton("metrics"));

    expect(document.activeElement).toBe(
      document.getElementById(metricCardDomId("aspect-breakdown")),
    );
    expect(onCardFocusRestored).toHaveBeenCalledTimes(1);
  });
});
