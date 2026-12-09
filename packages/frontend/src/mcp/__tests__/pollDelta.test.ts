/** @implements REQ-393 — client folding of delta poll answers. */
import { describe, expect, it, vi } from "vitest";
import { McpClient } from "../McpClient";
import { applyPollAnswer, isPolledTool } from "../pollDelta";

describe("pollDelta", () => {
  it("polls only the tools the server snapshots", () => {
    expect(isPolledTool("tree", {})).toBe(true);
    expect(isPolledTool("read_element", {})).toBe(false);
  });

  it("keeps the previous answer for an unchanged poll", () => {
    const previous = { cursor: "a", data: { x: 1 } };
    expect(applyPollAnswer({}, previous)).toBe(previous);
    expect(applyPollAnswer({}, undefined)).toBeUndefined();
  });

  it("applies edits, removals and identity inserts without mutating the base", () => {
    const base = { aspects: [{ id: "A", title: "old" }, { id: "C" }], gone: 1 };
    const previous = { cursor: "a", data: base };
    const next = applyPollAnswer({
      poll_cursor: "b",
      changes: [
        { path: ["aspects", 1], value: { id: "B" }, insert: true },
        { path: ["aspects", 0, "title"], value: "new" },
        { path: ["gone"], remove: true },
      ],
    }, previous);
    expect(next).toEqual({ cursor: "b", data: { aspects: [{ id: "A", title: "new" }, { id: "B" }, { id: "C" }] } });
    expect(base).toEqual({ aspects: [{ id: "A", title: "old" }, { id: "C" }], gone: 1 });
  });

  it("strips the cursor from a full answer", () => {
    expect(applyPollAnswer({ poll_cursor: "c", elements: [] }, undefined)).toEqual({ cursor: "c", data: { elements: [] } });
  });
});

// @implements REQ-504
describe.each(["pipeline_status", "projection_get", "tree", "list_all_elements"])("%s cursor recovery", (tool) => {
  it("unknown poll cursor retry", async () => {
    const refusal = { error: "Unknown poll cursor; open the screen again to start a new read" };
    const answers: object[] = [
      { poll_cursor: "old", aspects: [1] },
      refusal,
      { poll_cursor: "new", aspects: [2] },
      {},
      refusal,
      refusal,
    ];
    const sent: Array<Record<string, unknown>> = [];
    vi.stubGlobal("fetch", vi.fn(async (_url: string, init: RequestInit) => {
      sent.push(JSON.parse(String(init.body)).params.arguments);
      const answer = answers.shift()!;
      return new Response(JSON.stringify({ result: {
        content: [{ type: "text", text: JSON.stringify(answer) }], isError: "error" in answer,
      } }));
    }));
    try {
      const client = new McpClient("/api/mcp");
      const read = () => client.callToolJson(tool, {});
      expect(await read()).toEqual({ aspects: [1] });
      expect(await read()).toEqual({ aspects: [2] });
      expect(await read()).toEqual({ aspects: [2] });
      expect(sent.map((args) => args.poll_cursor)).toEqual([undefined, "old", undefined, "new"]);
      expect(sent[2]).toEqual({ poll: true });
      // One retry only: a refused repeat reaches the caller.
      await expect(read()).rejects.toThrow("Unknown poll cursor");
      expect(sent).toHaveLength(6);
      expect(sent[4]).toEqual({ poll: true, poll_cursor: "new" });
      expect(sent[5]).toEqual({ poll: true });
    } finally {
      vi.unstubAllGlobals();
    }
  });

  // @implements REQ-504
  it("lost cursor recovery for every polled tool", async () => {
    const client = new McpClient("/api/mcp");
    const args = tool === "projection_get" ? { name: "coverage" } : { limit: 20 };
    const options = { coalesce: false };
    const snapshots = new Set<string>();
    let version = 1;
    let serial = 0;
    const result = (answer: object, isError = false) => ({
      content: [{ type: "text", text: JSON.stringify(answer) }], isError,
    });
    const transport = vi.spyOn(client, "callTool").mockImplementation(async (_tool, request) => {
      if (request.poll_cursor) {
        // Lost cursors stay lost: resending one can never produce current data.
        if (!snapshots.has(String(request.poll_cursor))) {
          return result({ error: "Unknown poll cursor" }, true);
        }
        return result({});
      }
      const cursor = `cursor-${++serial}`;
      snapshots.add(cursor);
      return result({ poll_cursor: cursor, version });
    });
    const read = () => client.callToolJson(tool, args, options);
    expect(await read()).toEqual({ version: 1 });
    expect(transport.mock.calls[0]).toEqual([tool, { ...args, poll: true }, options]);

    for (const loss of ["restart", "eviction"]) {
      const staleCursor = `cursor-${serial}`;
      if (loss === "restart") snapshots.clear();
      else snapshots.delete(staleCursor);
      version++;
      const before = transport.mock.calls.length;
      expect(await read()).toEqual({ version });
      const newCursor = `cursor-${serial}`;
      expect(newCursor).not.toBe(staleCursor);
      expect(transport.mock.calls.slice(before)).toEqual([
        [tool, { ...args, poll: true, poll_cursor: staleCursor }, options],
        [tool, { ...args, poll: true }, options],
      ]);
      expect(await read()).toEqual({ version });
      expect(transport.mock.calls.slice(before + 2)).toEqual([
        [tool, { ...args, poll: true, poll_cursor: newCursor }, options],
      ]);
      expect(snapshots.has(staleCursor)).toBe(false);
    }
    expect(args).not.toHaveProperty("poll_cursor");
  });

  // @implements REQ-504
  it("keeps a newer cursor installed", async () => {
    const client = new McpClient("/api/mcp");
    const cursors: unknown[] = [];
    let refuse!: () => void;
    const result = (answer: object) => ({
      content: [{ type: "text", text: JSON.stringify(answer) }], isError: "error" in answer,
    });
    const replies: Array<() => Promise<unknown>> = [
      async () => result({ poll_cursor: "old", n: 1 }),
      // The slow reader holding "old".
      () => new Promise((resolve) => { refuse = () => resolve(result({ error: "Unknown poll cursor" })); }),
      async () => result({ poll_cursor: "peer", n: 2 }),
      async () => result({ poll_cursor: "late", n: 3 }),
      async () => result({}),
    ];
    vi.spyOn(client, "callTool").mockImplementation((_tool, args) => {
      cursors.push(args.poll_cursor);
      return replies.shift()!();
    });
    const read = () => client.callToolJson(tool, {});
    await read();
    const slow = read();
    await read();
    refuse();
    expect(await slow).toEqual({ n: 3 });
    expect(await read()).toEqual({ n: 2 });
    expect(cursors).toEqual([undefined, "old", "old", undefined, "peer"]);
  });
});
