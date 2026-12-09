// @vitest-environment jsdom
/**
 * WID-137 — the panel shows the last automatic validation from the stored
 * journal record: counts, open findings, or the failure; one read, no
 * validate call.
 *
 * @implements WID-137
 */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";

const callToolJson = vi.fn();
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("../../../components/ElementTicker", () => ({
  ElementTicker: ({ id }: { id: string }) => <b data-testid="ticker">{id}</b>,
}));
const mcp = { callToolJson };

import { AutoValidationPanel } from "../AutoValidationPanel";

async function render(payload: unknown) {
  callToolJson.mockReset();
  callToolJson.mockResolvedValue({ events: payload ? [{ payload }] : [] });
  const el = document.createElement("div");
  await act(async () => {
    createRoot(el).render(<AutoValidationPanel onSelectElement={() => {}} />);
  });
  return el;
}

describe("AutoValidationPanel", () => {
  it("shows counts and findings, reading only the journal", async () => {
    const el = await render({
      run_at: "2026-11-01T10:00:00Z",
      errors: ["REQ-1 has no test"],
      warnings: ["w"],
      breached: [],
    });
    expect(el.querySelector('[data-testid="auto-validation-summary"]')?.textContent).toContain("errors: 1, warnings: 1");
    expect(el.querySelector('[data-testid="ticker"]')?.textContent).toBe("REQ-1");
    expect(callToolJson).toHaveBeenCalledTimes(1);
    expect(callToolJson.mock.calls[0][0]).toBe("journal_query");
  });

  it("lists errors and warnings of the newest record only", async () => {
    const el = await render({ run_at: "t", errors: ["REQ-1 e"], warnings: ["REQ-2 w"] });
    const ids = [...el.querySelectorAll('[data-testid="ticker"]')].map((n) => n.textContent);
    expect(ids).toEqual(["REQ-1", "REQ-2"]);
    expect(callToolJson.mock.calls[0][1]).toMatchObject({ order: "desc", limit: 1 });
  });

  it("shows the failure of a failed run", async () => {
    const el = await render({ run_at: "t", failed: "store locked" });
    expect(el.querySelector('[data-testid="auto-validation-failed"]')?.textContent).toContain("store locked");
    expect(el.querySelector('[data-testid="auto-validation-summary"]')).toBeNull();
  });
});
