import { beforeEach, describe, expect, it, vi } from "vitest";
import { fetchElementAttributes, invalidateElementAttributes } from "../elementAttributes";
import type { ElementListClient } from "../elementList";

function client() {
  const callToolJson = vi.fn(async (_tool: string, args: Record<string, unknown>) => ({
    attributes: Object.fromEntries((args.element_ids as string[]).map((i) => [i, { n: i }])),
  }));
  return { callToolJson } as unknown as ElementListClient & { callToolJson: typeof callToolJson };
}

describe("fetchElementAttributes", () => {
  beforeEach(() => invalidateElementAttributes());

  it("batches ids requested together into one call", async () => {
    const mcp = client();
    const [a, b] = await Promise.all([
      fetchElementAttributes(mcp, ["A", "B"]),
      fetchElementAttributes(mcp, ["B", "C"]),
    ]);
    expect(mcp.callToolJson).toHaveBeenCalledTimes(1);
    expect(mcp.callToolJson.mock.calls[0][1]).toEqual({ element_ids: ["A", "B", "C"] });
    expect(a.B).toEqual({ n: "B" });
    expect(b.C).toEqual({ n: "C" });
  });

  it("serves cached ids and refetches after invalidation", async () => {
    const mcp = client();
    await fetchElementAttributes(mcp, ["A"]);
    await fetchElementAttributes(mcp, ["A"]);
    expect(mcp.callToolJson).toHaveBeenCalledTimes(1);
    invalidateElementAttributes();
    await fetchElementAttributes(mcp, ["A"]);
    expect(mcp.callToolJson).toHaveBeenCalledTimes(2);
  });
});
