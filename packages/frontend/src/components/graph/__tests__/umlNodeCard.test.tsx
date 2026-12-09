// @vitest-environment jsdom
import { renderToStaticMarkup } from "react-dom/server";
import { ReactFlowProvider } from "@xyflow/react";
import { describe, expect, it } from "vitest";
import { UmlNodeCard } from "../nodeCards/UmlNodeCard";
import { loadDiagramCatalog } from "@/graph/diagramCatalog";
import { buildTypeProfiles } from "@/graph/typeProfiles";

const data = { id: "C1", title: "Order", notation: "uml-class", element_type: "entity", rows: [{ id: "r1", title: "total", values: { type: "int", required: true, unique: true, default: 0 } }, { id: "o1", title: "submit()", values: { kind: "operation" } }] };

describe("uml class node compartments", () => {
  it("renders name and attribute compartments with name: type rows", () => {
    const html = renderToStaticMarkup(<ReactFlowProvider><UmlNodeCard {...({ data, selected: false, isConnectable: true } as unknown as React.ComponentProps<typeof UmlNodeCard>)} /></ReactFlowProvider>);
    expect(html).toContain("uml-compartment-name");
    expect(html).toContain("uml-compartment-attributes");
    expect(html).toContain("total");
    expect(html).toContain("total: int [1] {unique} = 0");
    expect(html).toContain("«entity»");
    expect(html).toContain("uml-compartment-operations");
    expect(html).toContain("submit()");
  });
});

describe("class notation from catalog", () => {
  it("passes uml-class / er-crowsfoot from the catalog into the class and er profiles", () => {
    const ps = new Map(buildTypeProfiles({ id: "a", aspect: "a", nodes: ["X"], edges: [], layout: "layered" }).map((p) => [p.id, p]));
    expect(ps.get("a:class")?.notation).toBe("uml-class");
    expect(ps.get("a:er")?.notation).toBe("er-crowsfoot");
  });
});

describe("class mermaid export matches drawing", () => {
  it("the class catalog entry exports through mermaid with the same notation it draws", () => {
    const cls = loadDiagramCatalog().find((t) => t.id === "class") as unknown as Record<string, unknown>;
    expect(cls.export).toBe("mermaid");
    expect(cls.notation).toBe("uml-class");
  });
});
