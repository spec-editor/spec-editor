// @vitest-environment jsdom
import { act, useState } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ElementSummary } from "@/graph/types";
import { useGraphEdits, type GraphEdits } from "../useGraphEdits";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const reload = vi.hoisted(() => vi.fn());
const invalidate = vi.hoisted(() => vi.fn());
vi.mock("@/mcp/elementList", () => ({ invalidateElementList: invalidate, reloadElementList: reload }));

const A = { id: "A-1", aspect: "implementation", element_type: "module", title: "A", status: "draft" } as ElementSummary;
const B = { id: "B-1", aspect: "implementation", element_type: "module", title: "B", status: "draft" } as ElementSummary;
const IDENTITY = { project_key: "test", project_path: "/test/project" };

/** Mounts the hook with a mocked MCP client — no canvas, no Editor view. */
function mount(callTool: (tool: string, args: Record<string, unknown>) => unknown) {
  const calls: [string, Record<string, unknown>][] = [];
  const mcp = {
    callToolJson: async (tool: string, args: Record<string, unknown>) => {
      calls.push([tool, args]);
      return callTool(tool, args);
    },
  } as never;
  const out = {} as { edits: GraphEdits; elements: ElementSummary[] | null };
  function Probe() {
    const [els, setEls] = useState<ElementSummary[] | null>([A, B]);
    out.elements = els;
    out.edits = useGraphEdits(mcp, els, setEls);
    return null;
  }
  const root = createRoot(document.createElement("div"));
  act(() => root.render(<Probe />));
  return { calls, out };
}

describe("useGraphEdits (COM-1101)", () => {
  beforeEach(() => {
    reload.mockReset();
    invalidate.mockReset();
    reload.mockImplementation(async () => ({ elements: [A, B] }));
  });

  it("connect patches locally, calls add_relationship, then invalidates and reloads", async () => {
    const { calls, out } = mount(() => ({ status: "ok" }));
    let ok = false;
    await act(async () => {
      ok = await out.edits.apply({ kind: "connect", source: "A-1", relType: "depends_on", target: "B-1" });
    });
    expect(ok).toBe(true);
    expect(calls[0][0]).toBe("add_relationship");
    expect(calls[0][1]).toMatchObject({ source_id: "A-1", rel_type: "depends_on", target_id: "B-1" });
    expect(invalidate).toHaveBeenCalledTimes(1);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(out.edits.canUndo).toBe(true);
  });

  it("rolls back and shows the server message verbatim on error", async () => {
    const { out } = mount(() => ({ status: "error", message: "rename refused: locked" }));
    await act(async () => {
      await out.edits.apply({ kind: "rename", id: "A-1", title: "New" });
    });
    expect(out.elements?.find((e) => e.id === "A-1")?.title).toBe("A");
    expect(out.edits.error).toBe("rename refused: locked");
    expect(out.edits.canUndo).toBe(false);
    expect(invalidate).not.toHaveBeenCalled();
  });

  it("rename writes with intent update", async () => {
    const { calls, out } = mount(() => ({ status: "ok" }));
    await act(async () => {
      await out.edits.apply({ kind: "rename", id: "A-1", title: "New" });
    });
    expect(calls[0][0]).toBe("write_element");
    expect(calls[0][1]).toMatchObject({ id: "A-1", title: "New", intent: "update" });
  });

  it("create writes with intent create and the given parent", async () => {
    const { calls, out } = mount(() => ({ status: "ok" }));
    await act(async () => {
      await out.edits.apply({
        kind: "create",
        element: { ...A, id: "N-1", title: "N", parent: "B-1" } as never,
      });
    });
    expect(calls[0][0]).toBe("write_element");
    expect(calls[0][1]).toMatchObject({ id: "N-1", parent: "B-1", intent: "create" });
  });

  it("undo applies the inverse through the same pipeline", async () => {
    const { calls, out } = mount(() => ({ status: "ok" }));
    await act(async () => {
      await out.edits.apply({ kind: "connect", source: "A-1", relType: "depends_on", target: "B-1" });
    });
    await act(async () => {
      await out.edits.undo();
    });
    expect(calls.map((c) => c[0])).toEqual(["add_relationship", "remove_relationship"]);
    expect(reload).toHaveBeenCalledTimes(2);
    expect(out.edits.canUndo).toBe(false);
  });

  it("delete reads the element, deletes it, and undo recreates it", async () => {
    const { calls, out } = mount((tool) => (tool === "get_project_info" ? IDENTITY : tool === "read_element" ? { content: "body" } : { status: "ok" }));
    await act(async () => {
      await out.edits.apply({ kind: "delete", id: "B-1", confirmed: true });
    });
    expect(calls.map((c) => c[0])).toEqual(["get_project_info", "read_element", "delete_element"]);
    expect(calls[2][1]).toEqual({ element_id: "B-1", force: true, ...IDENTITY });
    await act(async () => {
      await out.edits.undo();
    });
    const last = calls[calls.length - 1];
    expect(last[0]).toBe("write_element");
    expect(last[1]).toMatchObject({ id: "B-1", content: "body", intent: "create" });
  });

  // @implements COM-1849
  it("does not delete or reload when the server identity is missing", async () => {
    const { calls, out } = mount(() => ({ project_key: "test" }));
    await act(async () => {
      expect(await out.edits.apply({ kind: "delete", id: "B-1", confirmed: true })).toBe(false);
    });
    expect(calls.map(([tool]) => tool)).toEqual(["get_project_info"]);
    expect(out.elements).toEqual([A, B]);
    expect(out.edits.error).toContain("did not identify the project");
    expect(invalidate).not.toHaveBeenCalled();
    expect(reload).not.toHaveBeenCalled();
  });

  it("undo of create does not invent human confirmation for a source delete", async () => {
    const source = { ...A, id: "SRC-1", aspect: "sources", element_type: "source" };
    const { calls, out } = mount((tool) => tool === "get_project_info" ? IDENTITY :
      tool === "delete_element" ? { status: "error", message: "SRC elements are protected" } : { status: "ok" });
    reload.mockResolvedValue({ elements: [A, B, source] });
    await act(async () => {
      expect(await out.edits.apply({ kind: "create", element: source })).toBe(true);
    });
    await act(async () => {
      expect(await out.edits.undo()).toBe(false);
    });
    expect(calls.find(([tool]) => tool === "delete_element")?.[1]).toEqual({ element_id: source.id, force: false, ...IDENTITY });
    expect(out.elements).toContainEqual(source);
    expect(out.edits.error).toBe("SRC elements are protected");
  });
});
