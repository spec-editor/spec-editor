// @vitest-environment jsdom
/**
 * @implements WID-063 — the relationship editor has no confirm controls for
 * suspect links; a suspect link is only marked on its chip (SRC-166).
 */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import { RelationshipEditor } from "../RelationshipEditor";

const mcp = { callToolJson: vi.fn(async () => ({ status: "ok" })) };
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));

describe("RelationshipEditor — suspect links", () => {
  it("relationship editor has no confirm controls for suspect links", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    await act(async () => {
      createRoot(container).render(
        <RelationshipEditor
          elementId="MOD-001"
          aspect="modules"
          relationships={{
            depends_on: [
              { role: "depends_on", target: "MOD-002", suspect: true, changed_side: "target", changed_at: "2026-10-12T12:00:00Z" },
            ],
          }}
          titleFor={() => undefined}
          methodology={null}
          editable
          onChanged={() => {}}
        />,
      );
    });
    expect(container.querySelector('[data-testid="edit-rel-confirm-btn"]')).toBeNull();
    expect(container.querySelector('[data-testid="edit-rel-confirm-all-btn"]')).toBeNull();
    expect(container.textContent).not.toMatch(/Confirm/);
    const chip = container.querySelector('[data-testid="edit-rel-suspect-chip"]') as HTMLElement;
    expect(chip.className).toContain("edit-rel-target--attention");
    expect(chip.getAttribute("title")).toContain("the target changed");
  });
});
