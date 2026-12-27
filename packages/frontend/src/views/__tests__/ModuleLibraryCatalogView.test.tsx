// @vitest-environment jsdom
// @implements WID-168
// @implements WID-168.render_module_library_catalog
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { findView } from "@/shell/registry";
import { registerSpecSection } from "@/shell/specSection";
import {
  ModuleLibraryCatalogView,
  render_module_library_catalog,
  type ModuleCatalogEntry,
  type ModuleLibrarySearchResponse,
} from "../ModuleLibraryCatalogView";

const { callToolJson, mcp } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mcp: { callToolJson } };
});

vi.mock("@/mcp/McpContext", () => ({
  useMcp: () => mcp,
}));

function sampleEntry(overrides: Partial<ModuleCatalogEntry> = {}): ModuleCatalogEntry {
  return {
    id: "feedback-drawer",
    name: "Owner Feedback Drawer Widget",
    version: "1.0.0",
    description: "In-app feedback capture widget with element markers.",
    methodology: "waterfall",
    methodology_modification: 1,
    author: "spec-editor",
    price_usd: 15,
    rating: 4.9,
    tags: ["feedback", "ui"],
    element_count: 4,
    aspects: ["modules", "user_interface"],
    languages: ["python", "typescript"],
    semantic_score: 0.62,
    lexical_score: 0.25,
    search_score: 0.645,
    relevance_score: 0.64,
    fit_score: 0.99,
    fit: {
      score: 0.99,
      percent: 99,
      level: "high",
      label: "Compatible (99%)",
      compatible: true,
      included: false,
      methodology_match: true,
      modification_match: true,
      schema_valid: true,
      reasons: ["Matches methodology 'waterfall' (modification 1)"],
    },
    ...overrides,
  };
}

const BROWSE_MODULES: ModuleCatalogEntry[] = [
  sampleEntry(),
  sampleEntry({
    id: "subscription-billing",
    name: "Subscription Billing and Invoicing",
    version: "1.2.0",
    description: "Recurring credit card charges, invoices, and payment webhooks.",
    methodology: "waterfall",
    methodology_modification: 1,
    author: "fintech-labs",
    price_usd: 35,
    rating: 4.7,
    tags: ["billing", "invoices"],
    element_count: 3,
    relevance_score: 0.81,
  }),
  sampleEntry({
    id: "audit-ledger",
    name: "Immutable Compliance Audit Ledger",
    version: "2.0.0",
    description: "Hash-chained compliance audit trail.",
    methodology: "waterfall",
    methodology_modification: 2,
    author: "governance-team",
    price_usd: 0,
    rating: 4.5,
    tags: ["audit"],
    element_count: 2,
    fit_score: 0.6,
    fit: {
      score: 0.6,
      percent: 60,
      level: "partial",
      label: "Partial fit (60%)",
      compatible: false,
      included: true,
      methodology_match: true,
      modification_match: false,
      schema_valid: true,
      reasons: ["Targets 'waterfall' modification 2 (open project uses modification 1)"],
    },
  }),
];

function buildResponse(
  modules: ModuleCatalogEntry[],
  query = "",
  semanticStatus = query ? "ok" : "idle",
): ModuleLibrarySearchResponse {
  return {
    status: "ok",
    query,
    semantic_status: semanticStatus,
    project: {
      methodology: "waterfall",
      methodology_modification: 1,
      active_aspects: ["modules", "user_interface"],
      languages: ["python", "typescript"],
    },
    total_catalog: 3,
    count: modules.length,
    modules,
  };
}

function setInputValue(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")?.set;
  setter?.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
  input.dispatchEvent(new Event("change", { bubbles: true }));
}

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.useFakeTimers();
  callToolJson.mockReset();
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  if (root) await act(async () => root.unmount());
  host?.remove();
  vi.useRealTimers();
  vi.clearAllMocks();
});

describe("WID-168 ModuleLibraryCatalogView", () => {
  it("registers catalog as a Design × Text view in registerSpecSection", () => {
    registerSpecSection();
    const registered = findView("catalog");
    expect(registered).not.toBeNull();
    expect(registered?.section.id).toBe("spec");
    expect(registered?.view.label).toBe("Catalog");
    expect(registered?.view.timeAxis).toBe("design");
    expect(registered?.view.mediaAxis).toBe("text");
    expect(registered?.view.ownInspector).toBe(true);
    expect(registered?.view.component).toBe(ModuleLibraryCatalogView);
  });

  it("renders data-spec-id WID-168 and displays module metadata and project fit", async () => {
    callToolJson.mockResolvedValueOnce(buildResponse(BROWSE_MODULES, ""));

    await act(async () => {
      root.render(render_module_library_catalog());
    });

    const catalog = host.querySelector('[data-testid="view-module-library-catalog"]');
    expect(catalog).not.toBeNull();
    expect(catalog?.getAttribute("data-spec-id")).toBe("WID-168");
    expect(catalog?.getAttribute("data-loading")).toBe("false");
    expect(callToolJson).toHaveBeenCalledWith("search_module_library", {
      query: "",
      compatible_only: false,
      poll: false,
    });

    expect(host.querySelector('[data-testid="module-catalog-count"]')?.textContent).toBe(
      "3 of 3 modules",
    );
    expect(host.querySelector('[data-testid="module-catalog-project-context"]')?.textContent).toBe(
      "Open project: waterfall · mod 1",
    );

    const cards = Array.from(host.querySelectorAll('[data-testid="module-catalog-card"]'));
    expect(cards).toHaveLength(3);

    const first = cards[0];
    expect(first.querySelector('[data-testid="module-card-title"]')?.textContent).toBe(
      "Owner Feedback Drawer Widget",
    );
    expect(first.querySelector('[data-testid="module-card-methodology"]')?.textContent).toBe(
      "waterfall · mod 1",
    );
    expect(first.querySelector('[data-testid="module-card-author"]')?.textContent).toBe(
      "spec-editor",
    );
    expect(first.querySelector('[data-testid="module-card-price"]')?.textContent).toBe("$15.00");
    expect(first.querySelector('[data-testid="module-card-rating"]')?.textContent).toBe(
      "★ 4.9 / 5",
    );
    expect(first.querySelector('[data-testid="module-card-fit"]')?.textContent).toBe(
      "Compatible (99%)",
    );

    const third = cards[2];
    expect(third.querySelector('[data-testid="module-card-methodology"]')?.textContent).toBe(
      "waterfall · mod 2",
    );
    expect(third.querySelector('[data-testid="module-card-price"]')?.textContent).toBe("Free");
    expect(third.querySelector('[data-testid="module-card-fit"]')?.textContent).toBe(
      "Partial fit (60%)",
    );
    expect(third.querySelector('[data-testid="module-card-included"]')?.textContent).toBe(
      "Included",
    );
  });

  it("executes semantic search when typing a query and supports clearing and compatible-only filtering", async () => {
    callToolJson.mockImplementation(async (_tool: string, args: { query: string; compatible_only: boolean }) => {
      if (args.query === "recurring credit card invoices") {
        return buildResponse([BROWSE_MODULES[1]], args.query, "ok");
      }
      if (args.compatible_only) {
        return buildResponse(BROWSE_MODULES.slice(0, 2), args.query, "idle");
      }
      return buildResponse(BROWSE_MODULES, args.query, "idle");
    });

    await act(async () => {
      root.render(<ModuleLibraryCatalogView />);
    });

    const input = host.querySelector<HTMLInputElement>('[data-testid="module-catalog-search-input"]')!;
    expect(input).not.toBeNull();

    await act(async () => {
      setInputValue(input, "recurring credit card invoices");
    });
    expect(host.querySelector('[data-spec-id="WID-168"]')?.getAttribute("data-loading")).toBe("true");

    await act(async () => {
      vi.advanceTimersByTime(200);
    });

    const catalog = host.querySelector('[data-spec-id="WID-168"]')!;
    expect(catalog.getAttribute("data-loading")).toBe("false");
    expect(catalog.getAttribute("data-loaded-query")).toBe("recurring credit card invoices");
    expect(host.querySelector('[data-testid="module-catalog-search-mode"]')?.textContent).toBe(
      "Semantic match",
    );

    const cards = Array.from(host.querySelectorAll('[data-testid="module-catalog-card"]'));
    expect(cards).toHaveLength(1);
    expect(cards[0].getAttribute("data-module-id")).toBe("subscription-billing");
    expect(cards[0].querySelector('[data-testid="module-card-relevance"]')?.textContent).toBe(
      "Match 81%",
    );

    // Clear button restores full catalog immediately.
    const clearBtn = host.querySelector<HTMLButtonElement>('[data-testid="module-catalog-search-clear"]')!;
    await act(async () => {
      clearBtn.click();
    });
    expect(host.querySelectorAll('[data-testid="module-catalog-card"]')).toHaveLength(3);

    // Compatible-only filter requests compatible_only: true.
    const compatToggle = host.querySelector<HTMLInputElement>(
      '[data-testid="module-catalog-compatible-only"]',
    )!;
    await act(async () => {
      compatToggle.click();
    });
    expect(callToolJson).toHaveBeenLastCalledWith("search_module_library", {
      query: "",
      compatible_only: true,
      poll: false,
    });
    expect(host.querySelectorAll('[data-testid="module-catalog-card"]')).toHaveLength(2);
  });

  it("shows ErrorBanner on failure and recovers on Retry", async () => {
    callToolJson
      .mockRejectedValueOnce(new Error("Catalog backend unreachable"))
      .mockResolvedValueOnce(buildResponse([BROWSE_MODULES[0]], ""));

    await act(async () => {
      root.render(<ModuleLibraryCatalogView />);
    });

    expect(host.textContent).toContain("Catalog backend unreachable");

    const retryButton = Array.from(host.querySelectorAll("button")).find(
      (btn) => btn.textContent === "Retry",
    )!;
    expect(retryButton).not.toBeUndefined();

    await act(async () => {
      retryButton.click();
    });

    expect(host.querySelectorAll('[data-testid="module-catalog-card"]')).toHaveLength(1);
  });

  it("calls include_module and remove_module and hides actions in unauthorized view", async () => {
    callToolJson.mockImplementation(async (tool: string) => {
      if (tool === "include_module") {
        return { ok: true, source_id: "SRC-777", relay: { provisioned: true } };
      }
      if (tool === "remove_module") {
        return { ok: true, source_id: "SRC-777" };
      }
      return buildResponse(BROWSE_MODULES, "");
    });

    await act(async () => {
      root.render(<ModuleLibraryCatalogView />);
    });

    const addBtn = host.querySelector<HTMLButtonElement>('[data-testid="module-card-add"]')!;
    expect(addBtn).not.toBeNull();
    await act(async () => {
      addBtn.click();
    });
    expect(callToolJson).toHaveBeenCalledWith("include_module", {
      module_id: "feedback-drawer",
      version: "1.0.0",
    });
    expect(host.querySelector('[data-testid="module-card-notice"]')?.textContent).toContain(
      "SRC-777",
    );

    const removeBtn = host.querySelector<HTMLButtonElement>('[data-testid="module-card-remove"]')!;
    expect(removeBtn).not.toBeNull();
    await act(async () => {
      removeBtn.click();
    });
    expect(callToolJson).toHaveBeenCalledWith("remove_module", {
      module_id: "audit-ledger",
      reason: "Removed from Module Library UI",
    });

    // Unauthorized view hides both Add and Remove actions
    (window as unknown as Record<string, unknown>).__SPEC_EDITOR_UNAUTHORIZED_VIEW__ = true;
    try {
      await act(async () => {
        root.render(<ModuleLibraryCatalogView key="unauth" />);
      });
      expect(host.querySelector('[data-testid="module-card-add"]')).toBeNull();
      expect(host.querySelector('[data-testid="module-card-remove"]')).toBeNull();
    } finally {
      delete (window as unknown as Record<string, unknown>).__SPEC_EDITOR_UNAUTHORIZED_VIEW__;
    }
  });
});
