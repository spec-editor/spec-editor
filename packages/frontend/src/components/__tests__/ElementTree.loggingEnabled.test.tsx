// @vitest-environment jsdom
/**
 * @implements COM-1334
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { invalidateElementList } from "@/mcp/elementList";
import { ElementTree } from "../ElementTree";

const { mcp, callToolJson } = vi.hoisted(() => {
  const callToolJson = vi.fn(async (tool?: string): Promise<any> =>
    tool === "list_trace"
      ? { entries: [{ element: "MOD-001", host: "h", level: "debug", origin: "own" }] }
      : {
          elements: [
            { id: "MOD-001", aspect: "modules", element_type: "module", title: "Traced", status: "draft" },
            { id: "MOD-002", aspect: "modules", element_type: "module", title: "Plain", status: "draft" },
          ],
        },
  );
  return { callToolJson, mcp: { callToolJson } };
});
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => {} }));
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
beforeEach(() => {
  invalidateElementList();
  localStorage.setItem("specEditor.expandedAspects", JSON.stringify(["modules"]));
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)); });

describe("logging enabled", () => {
  it("logging enabled filter shows only traced elements and marks their rows", async () => {
    await act(async () => root.render(<ElementTree />));
    await flush();
    expect(host.querySelector('[data-element-id="MOD-002"]')).not.toBeNull();
    expect(host.querySelector('[data-testid="tree-traced-mark-MOD-001"]')).not.toBeNull();
    expect(host.querySelector('[data-testid="tree-traced-mark-MOD-002"]')).toBeNull();
    await act(async () => {
      (host.querySelector('[data-testid="tree-traced-toggle"]') as HTMLElement).click();
    });
    expect(host.querySelector('[data-element-id="MOD-001"]')).not.toBeNull();
    expect(host.querySelector('[data-element-id="MOD-002"]')).toBeNull();
  });
});
