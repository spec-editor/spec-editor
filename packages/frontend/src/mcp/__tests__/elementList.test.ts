/**
 * REQ-038: one page load makes at most one `list_all_elements` call.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ElementListClient } from "@/mcp/elementList";
import type { RequestOptions } from "@/mcp/McpClient";
import {
  LOAD_WINDOW_MS,
  fetchElementList,
  fetchElementTree,
  invalidateElementList,
  invalidateElementListAfterLoad,
  listLoadWindowLeft,
  reloadElementList,
  reloadElementTree,
} from "@/mcp/elementList";

/** A test double of the MCP client plus the spy behind it — the double
 * has to keep `callToolJson`'s own generic signature, hence the cast. */
function client() {
  const callToolJson = vi.fn(
    async (_tool: string, _args: Record<string, unknown>, _options?: RequestOptions) => ({
      elements: [{ id: "REQ-001" }],
    }),
  );
  const mcp: ElementListClient = {
    callToolJson: <T,>(tool: string, args: Record<string, unknown>, options?: RequestOptions) =>
      callToolJson(tool, args, options) as Promise<T>,
  };
  return { mcp, callToolJson };
}

beforeEach(() => {
  invalidateElementList();
});

it("assembles bounded tree pages once for concurrent readers (REQ-214)", async () => {
  const callToolJson = vi.fn()
    .mockResolvedValueOnce({ elements: [{ id: "REQ-1" }], total: 2, next_offset: 1 })
    .mockResolvedValueOnce({ elements: [{ id: "REQ-2", parent: "REQ-1" }], total: 2 });
  const [a, b] = await Promise.all([fetchElementTree({ callToolJson }), fetchElementTree({ callToolJson })]);
  expect(a).toBe(b);
  expect((a as { elements: { id: string }[] }).elements.map((e) => e.id)).toEqual(["REQ-1", "REQ-2"]);
  expect(callToolJson.mock.calls.map((c) => c[1])).toEqual([{ fields: "tree" }, { fields: "tree", offset: 1 }]);
});

describe("fetchElementList (REQ-038)", () => {
  it("calls the tool once for three callers of one page load", async () => {
    const { mcp, callToolJson } = client();

    const [a, b, c] = await Promise.all([
      fetchElementList<{ elements: { id: string }[] }>(mcp),
      fetchElementList<{ elements: { id: string }[] }>(mcp),
      fetchElementList<{ elements: { id: string }[] }>(mcp),
    ]);

    expect(callToolJson).toHaveBeenCalledTimes(1);
    expect(callToolJson.mock.calls[0][0]).toBe("list_all_elements");
    expect(a.elements[0].id).toBe("REQ-001");
    expect(b).toBe(a);
    expect(c).toBe(a);
  });

  it("shares the resolved list with a caller that mounts later", async () => {
    const { mcp, callToolJson } = client();

    await fetchElementList(mcp);
    const late = await fetchElementList<{ elements: { id: string }[] }>(mcp);

    expect(callToolJson).toHaveBeenCalledTimes(1);
    expect(late.elements[0].id).toBe("REQ-001");
  });

  // The one response has to serve every reader, including the ones that
  // show a subset (the tree's "Unlinked" toggle, the Orphan Elements
  // report): they select client-side on `is_unlinked`, because asking the
  // server for an `unlinked_only` slice would be a second call.
  it("always fetches the list unfiltered", async () => {
    const { mcp, callToolJson } = client();

    await fetchElementList(mcp);

    expect(callToolJson).toHaveBeenCalledWith("list_all_elements", {}, { coalesce: false });
  });

  it("does not remember a failed fetch", async () => {
    const callToolJson = vi
      .fn()
      .mockRejectedValueOnce(new Error("MCP down"))
      .mockResolvedValueOnce({ elements: [{ id: "REQ-001" }] });
    const mcp = { callToolJson };

    await expect(fetchElementList(mcp)).rejects.toThrow("MCP down");
    const retried = await fetchElementList<{ elements: { id: string }[] }>(mcp);

    expect(retried.elements[0].id).toBe("REQ-001");
  });

  it.each(["full-first", "tree-first"])("rejects a shared full-list JSON error for every reader (%s)", async (order) => {
    let finish!: (value: unknown) => void;
    const callToolJson = vi.fn()
      .mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }))
      .mockResolvedValueOnce({ elements: [{ id: "REQ-001" }] });
    const mcp = { callToolJson };
    // Both mount orders occur when a graph and its tree share one batch.
    // A JSON error must not become a cached, apparently empty lineage.
    const reads = order === "full-first"
      ? [fetchElementList(mcp), fetchElementTree(mcp)]
      : [fetchElementTree(mcp), fetchElementList(mcp)];
    const settled = Promise.allSettled(reads);
    // Let the deferred tree reader attach to the in-flight full batch.
    await new Promise((resolve) => setTimeout(resolve, 0));
    finish({ error: "model summary unavailable" });
    const results = await settled;
    expect(results).toEqual([
      { status: "rejected", reason: new Error("model summary unavailable") },
      { status: "rejected", reason: new Error("model summary unavailable") },
    ]);
    expect(callToolJson.mock.calls.map((c) => c[1])).toEqual([{}]);

    const recovered = await fetchElementTree<{ elements: { id: string }[] }>(mcp);
    expect(recovered.elements[0].id).toBe("REQ-001");
    expect(callToolJson.mock.calls.map((c) => c[1])).toEqual([{}, { fields: "tree" }]);
  });

  it("refetches after an invalidation (write/delete, SSE, project switch)", async () => {
    const { mcp, callToolJson } = client();

    await fetchElementList(mcp);
    invalidateElementList();
    await fetchElementList(mcp);

    expect(callToolJson).toHaveBeenCalledTimes(2);
  });

  it("reloadElementList refetches and seeds the shared result", async () => {
    const { mcp, callToolJson } = client();

    await fetchElementList(mcp);
    await reloadElementList(mcp);
    await fetchElementList(mcp);

    expect(callToolJson).toHaveBeenCalledTimes(2);
  });
});

describe("fetchElementTree — the light list", () => {
  it("asks for the tree fields, once for every caller, and never for the full list", async () => {
    const { mcp, callToolJson } = client();

    await Promise.all([fetchElementTree(mcp), fetchElementTree(mcp), fetchElementTree(mcp)]);

    expect(callToolJson).toHaveBeenCalledTimes(1);
    expect(callToolJson).toHaveBeenCalledWith("list_all_elements", { fields: "tree" }, { coalesce: false });
  });

  it("is cached apart from the full list: a full-list view fetches its own, lazily", async () => {
    const { mcp, callToolJson } = client();

    await fetchElementTree(mcp);
    await fetchElementList(mcp);
    await fetchElementTree(mcp);
    await fetchElementList(mcp);

    expect(callToolJson.mock.calls.map((c) => c[1])).toEqual([{ fields: "tree" }, {}]);
  });

  // @implements REQ-010 — no fallback to the full list for a server that predates `fields`.
  it("a refused light list fails instead of falling back to the full list", async () => {
    const callToolJson = vi
      .fn()
      .mockRejectedValueOnce(new Error("unexpected keyword argument 'fields'"))
      .mockResolvedValueOnce({ elements: [{ id: "REQ-001" }] });

    await expect(fetchElementTree({ callToolJson })).rejects.toThrow("fields");
    expect(callToolJson.mock.calls.map((c) => c[1])).toEqual([{ fields: "tree" }]);
  });

  it("an invalidation drops both lists; a tree reload refetches only the tree", async () => {
    const { mcp, callToolJson } = client();

    await fetchElementTree(mcp);
    await fetchElementList(mcp);
    await reloadElementTree(mcp);
    expect(callToolJson.mock.calls.map((c) => c[1])).toEqual([{ fields: "tree" }, {}, { fields: "tree" }]);

    await fetchElementList(mcp);
    expect(callToolJson.mock.calls.map((c) => c[1])).toEqual([{ fields: "tree" }, {}, { fields: "tree" }, {}]);
  });
});

describe("one mount of ?time=run&media=image&window=24h (REQ-073, REQ-099)", () => {
  it("issues each read once: one list_all_elements, one journal_query, one inbox", async () => {
    const { mcp, callToolJson } = client();

    // The trace map asks for the full list first; the tree readers (strip,
    // board) then share that answer instead of a `fields: "tree"` call.
    await fetchElementList(mcp);
    await fetchElementTree(mcp);
    await fetchElementTree(mcp);
    await mcp.callToolJson("journal_query", { since_ts: "24h", order: "asc", limit: 2000 });
    await mcp.callToolJson("inbox", { answered_since: "24h" });

    const count = (tool: string) => callToolJson.mock.calls.filter(([t]) => t === tool).length;
    expect(count("list_all_elements")).toBe(1);
    expect(count("journal_query")).toBe(1);
    expect(count("inbox")).toBe(1);
  });

  it("a tree read and a full read in the same commit share one list_all_elements", async () => {
    const { mcp, callToolJson } = client();

    // The strip asks for the tree first, the trace map for the full list in the same commit.
    const tree = fetchElementTree(mcp);
    const full = fetchElementList(mcp);
    await Promise.all([tree, full]);

    expect(callToolJson.mock.calls.map((c) => c[1])).toEqual([{}]);
  });
});

describe("a journal change while a screen loads (REQ-099)", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("a reader mounting after it shares the list just read; the list is dropped once it is old enough", async () => {
    vi.useFakeTimers();
    const { mcp, callToolJson } = client();

    await fetchElementList(mcp);
    invalidateElementListAfterLoad(mcp);
    invalidateElementListAfterLoad(mcp);
    await fetchElementList(mcp);
    expect(callToolJson).toHaveBeenCalledTimes(1);
    expect(listLoadWindowLeft(mcp)).toBe(LOAD_WINDOW_MS);

    await vi.advanceTimersByTimeAsync(LOAD_WINDOW_MS);
    expect(listLoadWindowLeft(mcp)).toBe(0);
    await fetchElementList(mcp);
    expect(callToolJson).toHaveBeenCalledTimes(2);
  });

  it("a direct write still drops the list at once", async () => {
    const { mcp, callToolJson } = client();

    await fetchElementList(mcp);
    invalidateElementListAfterLoad(mcp);
    invalidateElementList();
    await fetchElementList(mcp);

    expect(callToolJson).toHaveBeenCalledTimes(2);
  });
});
