/** @implements CON-158 */
import { describe, expect, it } from "vitest";
import type { ElementSummary } from "@/graph/types";
import { isTraceElement } from "@/views/traceScope";

const src = (id: string): ElementSummary => ({ id, aspect: "sources", title: id } as unknown as ElementSummary);

describe("trace scope", () => {
  it("trace scope treats all sources alike", () => {
    const sources = [src("SRC-1"), src("SRC-BUG-1")];
    expect(sources.filter(isTraceElement).map((e) => e.id)).toEqual(["SRC-1", "SRC-BUG-1"]);
  });
});
