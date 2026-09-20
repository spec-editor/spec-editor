import { describe, expect, it } from "vitest";
import { svgNodeToElementId } from "../nodeIds";

const KNOWN_IDS = [
  "MOD-001",
  "MOD-1",
  "SRC-BUG-1",
  "WID-007",
  "SCR-012",
  "ENT-1",
  "IMP-1",
];

describe("svgNodeToElementId", () => {
  it("maps a flowchart node id (dashes → underscores, trailing mermaid index)", () => {
    expect(svgNodeToElementId("flowchart-MOD_001-12", KNOWN_IDS)).toBe("MOD-001");
  });

  it("maps a flowchart node id for a multi-hyphen element id", () => {
    expect(svgNodeToElementId("flowchart-SRC_BUG_1-4", KNOWN_IDS)).toBe("SRC-BUG-1");
  });

  it("maps a classId node id", () => {
    expect(svgNodeToElementId("classId-MOD_001-0", KNOWN_IDS)).toBe("MOD-001");
  });

  it("maps an entity node id when the entity name already equals the id (no distinct title)", () => {
    expect(svgNodeToElementId("entity-ENT_1-0", KNOWN_IDS)).toBe("ENT-1");
  });

  it("falls back to a case-insensitive match against known ids", () => {
    expect(svgNodeToElementId("flowchart-wid_007-2", KNOWN_IDS)).toBe("WID-007");
  });

  it("resolves a bare element id with no diagram-type prefix at all", () => {
    expect(svgNodeToElementId("IMP_1", KNOWN_IDS)).toBe("IMP-1");
  });

  it("returns null for an ER node whose title doesn't match any known id (title-based, not id-based)", () => {
    // `_build_er_diagram` names ER nodes after the element's *title*, not
    // its id — e.g. an entity titled "Order" with id ENT-1 renders as
    // `entity-Order-0`, which cannot be recovered from `ENT-1` alone.
    expect(svgNodeToElementId("entity-Order-0", KNOWN_IDS)).toBeNull();
  });

  it("returns null for an unmapped/unknown node id", () => {
    expect(svgNodeToElementId("flowchart-UNKNOWN_999-0", KNOWN_IDS)).toBeNull();
  });

  it("returns null, undefined, or empty input", () => {
    expect(svgNodeToElementId(null, KNOWN_IDS)).toBeNull();
    expect(svgNodeToElementId(undefined, KNOWN_IDS)).toBeNull();
    expect(svgNodeToElementId("", KNOWN_IDS)).toBeNull();
  });

  // ── False positives: Mermaid's own internal ids, never real elements ──

  it("rejects the top-level mermaid container id", () => {
    expect(svgNodeToElementId("mermaid-123", KNOWN_IDS)).toBeNull();
    expect(svgNodeToElementId("mermaid-implementation", KNOWN_IDS)).toBeNull();
  });

  it("rejects edge ids", () => {
    expect(svgNodeToElementId("edge-MOD_001-WID_007-0", KNOWN_IDS)).toBeNull();
    expect(svgNodeToElementId("edgePath-1", KNOWN_IDS)).toBeNull();
    expect(svgNodeToElementId("edgeLabel-1", KNOWN_IDS)).toBeNull();
    expect(svgNodeToElementId("L-MOD_001-WID_007-0", KNOWN_IDS)).toBeNull();
  });

  it("rejects cluster (subgraph) ids", () => {
    expect(svgNodeToElementId("cluster-modules-0", KNOWN_IDS)).toBeNull();
    expect(svgNodeToElementId("clusterModules", KNOWN_IDS)).toBeNull();
  });

  it("accepts a Set as well as an array for knownIds", () => {
    const set = new Set(KNOWN_IDS);
    expect(svgNodeToElementId("flowchart-MOD_001-12", set)).toBe("MOD-001");
  });
});
