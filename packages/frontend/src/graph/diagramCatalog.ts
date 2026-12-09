/**
 * Diagram type catalog: the one list of diagram types for the Editor's type
 * switch, the Mermaid «Spec» view and `generate_diagram`.
 *
 * @implements COM-1221 — load_diagram_catalog, list_applicable_types
 */
import catalogJson from "@/config/diagram-types.json";

export interface DiagramType {
  id: string;
  label: string;
  tip: string;
  /** Element kinds the type applies to; empty = every kind. */
  elementKinds: string[];
  /** Relations the type applies to; empty = every relation. */
  relations: string[];
  layout: "layered" | "flow" | "er" | "time" | "radial";
  renderer: string;
  /** class/er only: the UmlNodeCard/UmlEdge notation the profile hands to the renderer. */
  notation?: "uml-class" | "er-crowsfoot";
}

export function loadDiagramCatalog(): DiagramType[] {
  return (catalogJson as { types: DiagramType[] }).types;
}

/** Catalog types applicable to the kinds/relations present in the current aspect/scope. */
export function listApplicableTypes(
  scope: { kinds: string[]; relations?: string[] },
  catalog: DiagramType[] = loadDiagramCatalog(),
): DiagramType[] {
  const rels = scope.relations ?? [];
  return catalog.filter(
    (t) =>
      (t.elementKinds.length === 0 || t.elementKinds.some((k) => scope.kinds.includes(k))) &&
      (t.relations.length === 0 || t.relations.some((r) => rels.includes(r))),
  );
}
