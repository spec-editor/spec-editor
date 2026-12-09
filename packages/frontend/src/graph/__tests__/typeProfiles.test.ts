/** @implements COM-1221 @implements COM-1223 — build_type_profiles / register_type_profile. */
import { describe, expect, it } from "vitest";
import { loadDiagramCatalog } from "../diagramCatalog";
import type { GraphProfile } from "../profile";
import { buildTypeProfiles, pluginTypeProfiles } from "../typeProfiles";

const base: GraphProfile = {
  id: "modules", aspect: "modules", nodes: ["component"], edges: ["depends_on"], layout: "layered",
};

describe("diagram type profiles", () => {
  const profiles = buildTypeProfiles(base);

  it("returns one profile per catalog type, 11 in all", () => {
    expect(loadDiagramCatalog()).toHaveLength(11);
    expect(profiles.map((p) => p.id)).toEqual(loadDiagramCatalog().map((t) => `modules:${t.id}`));
  });

  it("draws pie as a chart and flowchart with flow edges", () => {
    expect(profiles.find((p) => p.id === "modules:pie")?.renderer).toBe("chart");
    expect(profiles.find((p) => p.id === "modules:flowchart")?.edges).toContain("next_step");
  });
});

describe("type profile derivation", () => {
  it("takes layout and notation per type from the catalog", () => {
    for (const t of loadDiagramCatalog()) {
      const p = buildTypeProfiles(base).find((x) => x.id === `modules:${t.id}`)!;
      expect(p.layout).toBe(t.layout);
      expect(p.notation).toBe(t.notation);
    }
  });
});

describe("class and er profiles differ", () => {
  it("by notation", () => {
    const get = (id: string) => buildTypeProfiles(base).find((p) => p.id === `modules:${id}`)!;
    expect(get("class").notation).toBe("uml-class");
    expect(get("er").notation).toBe("er-crowsfoot");
  });
});

describe("plugin type profile", () => {
  it("adds a registered profile whose type is not in the catalog", () => {
    const extra = { id: "modules:custom", aspect: "modules", label: "Custom" } as never;
    const out = pluginTypeProfiles(base, [extra, { id: "modules:pie", aspect: "modules" } as never]);
    expect(out.map((p) => p.id)).toEqual(["modules:custom"]);
    expect(out[0].label).toBe("Custom");
  });
});
