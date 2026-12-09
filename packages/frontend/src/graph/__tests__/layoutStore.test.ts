import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Point } from "../layout";
import { clearLayout, loadLayout, mergeLayout, saveNodePosition, type LayoutClient } from "../layoutStore";

/** @implements COM-1109 — layout_store: precedence, per-node override, failure of the MCP save, Re-layout. */

const KEY = "graph-layout:user_scenarios:DSC-1";

function memoryStorage() {
  const data = new Map<string, string>();
  return {
    data,
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => void data.set(k, v),
    removeItem: (k: string) => void data.delete(k),
  };
}

/** An MCP double holding one sidecar layout; `failSet` makes `set_view_layout` reject. */
function sidecar(initial: Record<string, Point> | null, failSet = false) {
  const state = { positions: initial, calls: [] as string[] };
  const mcp: LayoutClient = {
    callToolJson: async <T,>(tool: string, args: Record<string, unknown>) => {
      state.calls.push(tool);
      if (tool === "set_view_layout") {
        if (failSet) throw new Error("server down");
        state.positions = (args.layout as { positions: Record<string, Point> }).positions;
        return { saved: true } as T;
      }
      return { layout: state.positions ? { positions: state.positions } : null } as T;
    },
  };
  return { state, mcp };
}

describe("layoutStore", () => {
  let storage: ReturnType<typeof memoryStorage>;
  beforeEach(() => {
    storage = memoryStorage();
    vi.stubGlobal("window", { localStorage: storage });
  });
  afterEach(() => vi.unstubAllGlobals());

  const computed = () =>
    new Map<string, Point>([
      ["STP-1", { x: 0, y: 0 }],
      ["STP-2", { x: 200, y: 0 }],
    ]);

  it("reads localStorage first, without asking MCP", async () => {
    storage.setItem(KEY, JSON.stringify({ "STP-1": { x: 5, y: 6 } }));
    const { state, mcp } = sidecar({ "STP-1": { x: 70, y: 80 } });
    expect(await loadLayout(mcp, "user_scenarios", "DSC-1")).toEqual({ "STP-1": { x: 5, y: 6 } });
    expect(state.calls).toEqual([]);
  });

  it("reads MCP get_view_layout when localStorage has nothing", async () => {
    const { state, mcp } = sidecar({ "STP-1": { x: 70, y: 80 } });
    expect(await loadLayout(mcp, "user_scenarios", "DSC-1")).toEqual({ "STP-1": { x: 70, y: 80 } });
    expect(state.calls).toEqual(["get_view_layout"]);
  });

  it("falls back to the computed layout when neither store has positions", async () => {
    const { mcp } = sidecar(null);
    const saved = await loadLayout(mcp, "user_scenarios", "DSC-1");
    expect(saved).toBeNull();
    expect(mergeLayout(computed(), saved)).toEqual(computed());
  });

  it("a saved position overrides its node only; one for a node not on the canvas is ignored", () => {
    const merged = mergeLayout(computed(), { "STP-2": { x: 9, y: 9 }, "STP-404": { x: 1, y: 1 } });
    expect(merged.get("STP-1")).toEqual({ x: 0, y: 0 });
    expect(merged.get("STP-2")).toEqual({ x: 9, y: 9 });
    expect(merged.has("STP-404")).toBe(false);
  });

  it("a dragged position goes to localStorage and to set_view_layout, per profile and scope", async () => {
    const { state, mcp } = sidecar(null);
    await saveNodePosition(mcp, "user_scenarios", "DSC-1", "STP-1", { x: 3, y: 4 });
    await saveNodePosition(mcp, "user_scenarios", "DSC-1", "STP-2", { x: 7, y: 8 });
    const both = { "STP-1": { x: 3, y: 4 }, "STP-2": { x: 7, y: 8 } };
    expect(JSON.parse(storage.getItem(KEY)!)).toEqual(both);
    expect(state.positions).toEqual(both);
    expect(storage.getItem("graph-layout:user_scenarios:DSC-2")).toBeNull();
  });

  it("keeps the localStorage position when set_view_layout fails", async () => {
    const { mcp } = sidecar(null, true);
    await saveNodePosition(mcp, "user_scenarios", "DSC-1", "STP-1", { x: 3, y: 4 });
    expect(await loadLayout(mcp, "user_scenarios", "DSC-1")).toEqual({ "STP-1": { x: 3, y: 4 } });
  });

  it("Re-layout discards the positions in localStorage and in the sidecar", async () => {
    const { state, mcp } = sidecar(null);
    await saveNodePosition(mcp, "user_scenarios", "DSC-1", "STP-1", { x: 3, y: 4 });
    await clearLayout(mcp, "user_scenarios", "DSC-1");
    expect(storage.getItem(KEY)).toBeNull();
    expect(state.positions).toEqual({});
    expect(mergeLayout(computed(), await loadLayout(mcp, "user_scenarios", "DSC-1"))).toEqual(computed());
  });
});
