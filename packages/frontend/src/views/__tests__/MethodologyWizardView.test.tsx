// @vitest-environment jsdom
// @implements WID-169
// @implements WID-169.render_methodology_wizard
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { findView } from "@/shell/registry";
import { registerSpecSection } from "@/shell/specSection";
import {
  MethodologyWizardView,
  render_methodology_wizard,
  type ProposeStartMethodologyResponse,
} from "../MethodologyWizardView";

const { callToolJson, mcp } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mcp: { callToolJson } };
});

vi.mock("@/mcp/McpContext", () => ({
  useMcp: () => mcp,
}));

function sampleProposal(
  overrides: Partial<ProposeStartMethodologyResponse> = {},
): ProposeStartMethodologyResponse {
  return {
    status: "ok",
    source: "catalog",
    input_mode: "description",
    product_description: "Fintech payment ledger and compliance reporting",
    repository_path: "",
    repository_signals: [],
    proposed_methodology: {
      name: "fintech",
      title: "Fintech",
      description: "Methodology for financial services, ledgers, and compliance.",
      domain: "fintech",
      industry: "fintech",
      language: "en",
      score: 6.0,
      paid: false,
      price_usd: 0,
      reasons: ["domain 'fintech' matches: ['fintech']", "tags match: ['payment']"],
      topics: [
        {
          name: "requirements",
          title: "Requirements",
          description: "Functional and regulatory requirements",
          element_types: ["requirement", "constraint"],
          reason:
            "Functional and regulatory requirements Included for your product description (domain 'fintech' matches: ['fintech']).",
        },
        {
          name: "compliance",
          title: "Compliance",
          description: "Audit trail and financial controls",
          element_types: ["control", "policy"],
          reason:
            "Audit trail and financial controls Included for your product description (tags match: ['payment']).",
        },
      ],
    },
    alternatives: [
      {
        name: "waterfall",
        title: "Waterfall",
        domain: "general",
        score: 1.0,
        reasons: ["description matches: ['reporting']"],
      },
    ],
    requires_confirmation: true,
    ...overrides,
  };
}

function setFieldValue(
  el: HTMLInputElement | HTMLTextAreaElement,
  value: string,
) {
  const proto =
    el instanceof HTMLTextAreaElement
      ? window.HTMLTextAreaElement.prototype
      : window.HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
  setter?.call(el, value);
  el.dispatchEvent(new Event("input", { bubbles: true }));
  el.dispatchEvent(new Event("change", { bubbles: true }));
}

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  callToolJson.mockReset();
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  if (root) await act(async () => root.unmount());
  host?.remove();
  vi.clearAllMocks();
});

describe("WID-169 MethodologyWizardView", () => {
  it("registers methodology-wizard as a Design × Text view in registerSpecSection", () => {
    registerSpecSection();
    const registered = findView("methodology-wizard");
    expect(registered).not.toBeNull();
    expect(registered?.section.id).toBe("spec");
    expect(registered?.view.label).toBe("Methodology wizard");
    expect(registered?.view.timeAxis).toBe("design");
    expect(registered?.view.mediaAxis).toBe("text");
    expect(registered?.view.ownInspector).toBe(true);
    expect(registered?.view.component).toBe(MethodologyWizardView);
  });

  it("renders data-spec-id WID-169 and proposes a methodology with topic reasons from product description", async () => {
    const onConfirm = vi.fn();
    callToolJson.mockResolvedValueOnce(sampleProposal());

    await act(async () => {
      root.render(render_methodology_wizard({ onConfirm }));
    });

    const wizard = host.querySelector('[data-testid="view-methodology-wizard"]');
    expect(wizard).not.toBeNull();
    expect(wizard?.getAttribute("data-spec-id")).toBe("WID-169");

    const descInput = host.querySelector<HTMLTextAreaElement>(
      '[data-testid="methodology-wizard-description"]',
    )!;
    await act(async () => {
      setFieldValue(descInput, "Fintech payment ledger and compliance reporting");
    });

    const form = host.querySelector<HTMLFormElement>(
      '[data-testid="methodology-wizard-form"]',
    )!;
    await act(async () => {
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });

    expect(callToolJson).toHaveBeenCalledWith("propose_start_methodology", {
      product_description: "Fintech payment ledger and compliance reporting",
      repository_path: "",
      use_generator: false,
    });

    expect(
      host.querySelector('[data-testid="methodology-wizard-proposed-name"]')
        ?.textContent,
    ).toBe("Fintech");
    expect(
      host.querySelector('[data-testid="methodology-wizard-source-badge"]')
        ?.textContent,
    ).toBe("Catalog match");

    const topics = Array.from(
      host.querySelectorAll('[data-testid="methodology-wizard-topic-card"]'),
    );
    expect(topics).toHaveLength(2);
    expect(
      topics[0].querySelector('[data-testid="methodology-wizard-topic-title"]')
        ?.textContent,
    ).toBe("Requirements");
    expect(
      topics[0].querySelector('[data-testid="methodology-wizard-topic-reason"]')
        ?.textContent,
    ).toContain("fintech");

    const confirmBtn = host.querySelector<HTMLButtonElement>(
      '[data-testid="methodology-wizard-confirm"]',
    )!;
    await act(async () => {
      confirmBtn.click();
    });

    expect(onConfirm).toHaveBeenCalledTimes(1);
    expect(onConfirm.mock.calls[0][0]).toBe("fintech");
    expect(
      host.querySelector('[data-testid="methodology-wizard-confirmed"]')
        ?.textContent,
    ).toContain("Fintech");
  });

  it("submits repository path and displays detected repository signals", async () => {
    callToolJson.mockResolvedValueOnce(
      sampleProposal({
        input_mode: "repository",
        product_description: "",
        repository_path: "/tmp/sample-fintech-repo",
        repository_signals: [
          "Detected repository files: README.md, pyproject.toml",
          "Top-level folders: ledger, payments",
        ],
      }),
    );

    await act(async () => {
      root.render(<MethodologyWizardView />);
    });

    const repoInput = host.querySelector<HTMLInputElement>(
      '[data-testid="methodology-wizard-repository"]',
    )!;
    await act(async () => {
      setFieldValue(repoInput, "/tmp/sample-fintech-repo");
    });

    const form = host.querySelector<HTMLFormElement>(
      '[data-testid="methodology-wizard-form"]',
    )!;
    await act(async () => {
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });

    expect(callToolJson).toHaveBeenCalledWith("propose_start_methodology", {
      product_description: "",
      repository_path: "/tmp/sample-fintech-repo",
      use_generator: false,
    });

    const signalsBox = host.querySelector(
      '[data-testid="methodology-wizard-signals"]',
    );
    expect(signalsBox?.textContent).toContain("README.md, pyproject.toml");
    expect(signalsBox?.textContent).toContain("ledger, payments");
  });

  it("validates non-empty input before calling MCP and recovers from MCP errors on Retry", async () => {
    await act(async () => {
      root.render(<MethodologyWizardView />);
    });

    const form = host.querySelector<HTMLFormElement>(
      '[data-testid="methodology-wizard-form"]',
    )!;
    await act(async () => {
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });

    expect(callToolJson).not.toHaveBeenCalled();
    expect(
      host.querySelector('[data-testid="methodology-wizard-validation-error"]')
        ?.textContent,
    ).toContain("Enter a product description or a repository path");

    callToolJson
      .mockRejectedValueOnce(new Error("MCP server unavailable"))
      .mockResolvedValueOnce(sampleProposal());

    const descInput = host.querySelector<HTMLTextAreaElement>(
      '[data-testid="methodology-wizard-description"]',
    )!;
    await act(async () => {
      setFieldValue(descInput, "Fintech payment ledger");
    });
    await act(async () => {
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });

    expect(host.textContent).toContain("MCP server unavailable");

    const retryBtn = Array.from(host.querySelectorAll("button")).find(
      (btn) => btn.textContent === "Retry",
    )!;
    expect(retryBtn).not.toBeUndefined();
    await act(async () => {
      retryBtn.click();
    });

    expect(
      host.querySelector('[data-testid="methodology-wizard-proposed-name"]')
        ?.textContent,
    ).toBe("Fintech");
  });
});
