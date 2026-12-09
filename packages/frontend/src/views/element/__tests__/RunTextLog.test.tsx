// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import { RunTextLog } from "../RunTextLog";

const { callToolJson } = vi.hoisted(() => ({
  callToolJson: vi.fn(async (tool: string) => {
    if (tool === "read_element") return { title: "Run error" };
    if (tool !== "query_runtime") return {};
    if (repeats.current) {
      return {
        events: [1, 2, 3, 4, 5, 6].map((seq) => ({
          seq,
          ts: `2026-01-01T10:00:0${seq}Z`,
          level: "error",
          element_id: "COM-1",
          operation: "run_error",
          message: "boom",
        })),
      };
    }
    const line = (seq: number, id: string) => ({
      seq,
      ts: "2026-01-01T10:00:00Z",
      level: "info",
      element_id: id,
      operation: "write_element",
      message: `write_element ${id} by analysis-coordinator run run-7 in 3 ms`,
    });
    return { events: [line(1, "COM-469"), line(2, "COM-329")] };
  }),
}));

const repeats = vi.hoisted(() => ({ current: false }));
const mcp = vi.hoisted(() => ({ current: null as unknown }));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp.current }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

/** @implements COM-1294 */
describe("run text", () => {
  it("run text distinct lines for distinct elements", async () => {
    mcp.current = { callToolJson };
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    await act(async () => {
      root.render(<RunTextLog />);
    });
    expect(container.querySelector('[data-testid="run-text-log"]')?.getAttribute("data-spec-id")).toBe("WID-101");
    const lines = [...container.querySelectorAll('[data-testid="run-text-log-line"]')].map((l) => l.textContent ?? "");
    expect(lines).toHaveLength(2);
    expect(lines[0]).not.toBe(lines[1]);
    expect(lines[0]).toContain("COM-469");
    expect(lines[1]).toContain("COM-329");
    for (const l of lines) for (const part of ["write_element", "analysis-coordinator", "run-7", "ms"]) expect(l).toContain(part);
    await act(async () => root.unmount());
  });

  it("run text log collapses repeats", async () => {
    repeats.current = true;
    mcp.current = { callToolJson };
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    await act(async () => {
      root.render(<RunTextLog />);
    });
    const lines = [...container.querySelectorAll('[data-testid="run-text-log-line"]')];
    expect(lines).toHaveLength(1);
    expect(lines[0].textContent).toContain("×6");
    expect(lines[0].querySelector('[data-field="element"]')?.textContent).toBe("COM-1 Run error");
    await act(async () => {
      (lines[0].querySelector('[data-testid="run-text-log-count"]') as HTMLElement).click();
    });
    expect(container.querySelector('[data-testid="run-text-log-times"]')).not.toBeNull();
    repeats.current = false;
    await act(async () => root.unmount());
  });
});
