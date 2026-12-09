// @vitest-environment jsdom
import { renderToStaticMarkup } from "react-dom/server";
import { ReactFlowProvider } from "@xyflow/react";
import { describe, expect, it } from "vitest";
import { umlEnds } from "../edges/UmlEdge";
import { UmlNodeCard } from "../nodeCards/UmlNodeCard";

describe("er crowsfoot table", () => {
  it("draws PK/FK markers and crow's-foot ends", () => {
    const data = { id: "E1", title: "Order", notation: "er-crowsfoot", rows: [{ id: "r1", title: "id", values: { key: "PK" } }] };
    const html = renderToStaticMarkup(<ReactFlowProvider><UmlNodeCard {...({ data, selected: false, isConnectable: true } as unknown as React.ComponentProps<typeof UmlNodeCard>)} /></ReactFlowProvider>);
    expect(html).toContain("PK");
    expect(umlEnds("er-crowsfoot", "x")).toMatchObject({ source: "bar", target: "crowfoot" });
  });
});
