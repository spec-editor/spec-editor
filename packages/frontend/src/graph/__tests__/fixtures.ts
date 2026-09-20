/**
 * Shared fixtures for graph module tests.
 */
import type { ElementSummary } from "../types";

function el(partial: Partial<ElementSummary> & { id: string }): ElementSummary {
  return {
    aspect: "modules",
    element_type: "requirement",
    title: partial.id,
    status: "confirmed",
    parent: null,
    children: [],
    relationships: {},
    derived_from: [],
    tags: [],
    attributes: {},
    ...partial,
  };
}

/**
 * 13 elements covering every `HealthStatus`:
 * - bug: SRC-BUG-041, SRC-BUG-002 (open)
 * - violated: REQ-VIOLATED (direct `violates`), REQ-VIOLATED-FALLBACK (via
 *   `derived_from` fallback because SRC-BUG-002 has no `violates` edge)
 * - affected: IMPL-AFFECTED (`implements` REQ-VIOLATED)
 * - hole: REQ-HOLE, REQ-CHILD (leaf requirement aspects, no implements/tested_by)
 * - deprecated: IMPL-DEPRECATED, SRC-BUG-999 (closed bug, status deprecated)
 * - ok: REQ-OK, IMPL-OK, TEST-OK, REQ-PARENT (has children so not a "leaf" hole)
 */
export function healthFixtureElements(): ElementSummary[] {
  return [
    el({
      id: "SRC-BUG-041",
      aspect: "sources",
      element_type: "bug",
      status: "open",
      relationships: { violates: [{ role: "violates", target: "REQ-VIOLATED" }] },
    }),
    el({
      id: "SRC-BUG-002",
      aspect: "sources",
      element_type: "bug",
      status: "open",
    }),
    el({
      id: "SRC-BUG-999",
      aspect: "sources",
      element_type: "bug",
      status: "deprecated",
    }),
    el({ id: "REQ-VIOLATED", aspect: "modules", status: "confirmed" }),
    el({
      id: "REQ-VIOLATED-FALLBACK",
      aspect: "modules",
      status: "confirmed",
      derived_from: ["SRC-BUG-002"],
    }),
    el({
      id: "IMPL-AFFECTED",
      aspect: "implementation",
      element_type: "module",
      status: "confirmed",
      relationships: { implements: [{ role: "implements", target: "REQ-VIOLATED" }] },
    }),
    el({
      id: "REQ-HOLE",
      aspect: "user_scenarios",
      status: "draft",
    }),
    el({
      id: "REQ-OK",
      aspect: "data_entities",
      status: "confirmed",
      relationships: { tested_by: [{ role: "tested_by", target: "TEST-OK" }] },
    }),
    el({
      id: "IMPL-OK",
      aspect: "implementation",
      element_type: "module",
      status: "confirmed",
      relationships: { implements: [{ role: "implements", target: "REQ-OK" }] },
    }),
    el({
      id: "TEST-OK",
      aspect: "implementation",
      element_type: "test_case",
      status: "confirmed",
    }),
    el({
      id: "REQ-PARENT",
      aspect: "non_functional",
      status: "draft",
      children: ["REQ-CHILD"],
    }),
    el({
      id: "REQ-CHILD",
      aspect: "non_functional",
      status: "draft",
      parent: "REQ-PARENT",
    }),
    el({
      id: "IMPL-DEPRECATED",
      aspect: "implementation",
      element_type: "module",
      status: "deprecated",
    }),
  ];
}

const REQUIREMENT_ASPECTS_FOR_FIXTURE = [
  "modules",
  "user_scenarios",
  "user_interface",
  "data_entities",
  "non_functional",
];
const ALL_ASPECTS_FOR_FIXTURE = [
  "sources",
  ...REQUIREMENT_ASPECTS_FOR_FIXTURE,
  "implementation",
  "metrics",
];
const STATUSES_FOR_FIXTURE = ["draft", "reviewed", "confirmed", "deprecated"];

function rel(role: string, target: string) {
  return { role, target };
}

/**
 * Generate a synthetic ~500-node / ~1100-edge dataset for performance
 * assertions, shaped like a real trace graph: a shallow parent hierarchy per
 * requirement aspect, plus cross-aspect relationships (implements, tested_by,
 * violates, resolves, navigates_to, measures, deployed_to, builds,
 * references) similar to what `list_all_elements` returns for a real
 * project. (A naive generator that also threads a single dependency chain
 * through every node regardless of aspect was tried first and made dagre's
 * rank assignment pathologically slow — see layout.test.ts for the measured
 * numbers and discussion.)
 */
export function generateLargeElementSet(n = 500): ElementSummary[] {
  const perAspect = Math.floor(n / ALL_ASPECTS_FOR_FIXTURE.length);
  const byAspect = new Map<string, string[]>(
    ALL_ASPECTS_FOR_FIXTURE.map((a) => [a, []]),
  );
  const aspectById = new Map<string, string>();

  let counter = 0;
  const nextId = () => `EL-${counter++}`;
  for (const aspect of ALL_ASPECTS_FOR_FIXTURE) {
    const bucket = byAspect.get(aspect)!;
    for (let i = 0; i < perAspect; i++) {
      const id = nextId();
      bucket.push(id);
      aspectById.set(id, aspect);
    }
  }
  while (aspectById.size < n) {
    const id = nextId();
    byAspect.get("modules")!.push(id);
    aspectById.set(id, "modules");
  }

  const parentOf = new Map<string, string>();
  const relationshipsById = new Map<
    string,
    Record<string, { role: string; target: string }[]>
  >();
  const addRel = (sourceId: string, relType: string, targetId: string) => {
    const bucket = relationshipsById.get(sourceId) ?? {};
    (bucket[relType] ??= []).push(rel(relType, targetId));
    relationshipsById.set(sourceId, bucket);
  };

  // Shallow parent hierarchy per requirement aspect: the first 20% of each
  // aspect are roots, the rest attach directly to one of those roots.
  for (const aspect of REQUIREMENT_ASPECTS_FOR_FIXTURE) {
    const list = byAspect.get(aspect)!;
    const rootCount = Math.max(1, Math.floor(list.length * 0.2));
    for (let i = rootCount; i < list.length; i++) {
      parentOf.set(list[i], list[i % rootCount]);
    }
  }

  const modules = byAspect.get("modules")!;
  const impls = byAspect.get("implementation")!;
  const sources = byAspect.get("sources")!;
  const uiStates = byAspect.get("user_interface")!;
  const metrics = byAspect.get("metrics")!;
  const userScenarios = byAspect.get("user_scenarios")!;

  // implementation --implements--> modules (2 per impl node)
  impls.forEach((implId, i) => {
    addRel(implId, "implements", modules[i % modules.length]);
    addRel(implId, "implements", modules[(i * 7 + 3) % modules.length]);
  });
  // every requirement --tested_by--> an implementation (test) node
  let ti = 0;
  for (const aspect of REQUIREMENT_ASPECTS_FOR_FIXTURE) {
    for (const reqId of byAspect.get(aspect)!) {
      addRel(reqId, "tested_by", impls[ti % impls.length]);
      ti++;
    }
  }
  // sparse local depends_on within implementation only (not a full chain)
  for (let i = 0; i + 1 < impls.length; i += 4) {
    addRel(impls[i], "depends_on", impls[i + 1]);
  }
  // sources --violates/resolves--> modules
  sources.forEach((sid, i) => {
    addRel(sid, "violates", modules[i % modules.length]);
    if (i % 2 === 0) addRel(sid, "resolves", modules[(i + 5) % modules.length]);
  });
  // sparse local navigates_to within UI states
  for (let i = 0; i + 1 < uiStates.length; i += 4) {
    addRel(uiStates[i], "navigates_to", uiStates[i + 1]);
  }
  // metrics --measures--> modules / implementation
  metrics.forEach((mid, i) => {
    addRel(mid, "measures", modules[i % modules.length]);
    addRel(mid, "measures", impls[i % impls.length]);
  });
  // implementation --deployed_to/builds--> modules (stand-in targets)
  impls.forEach((iid, i) => {
    if (i % 2 === 0) addRel(iid, "deployed_to", modules[(i + 1) % modules.length]);
    addRel(iid, "builds", modules[(i + 9) % modules.length]);
  });
  // user_scenarios --references--> user_interface
  userScenarios.forEach((sid, i) => {
    addRel(sid, "references", uiStates[i % uiStates.length]);
  });

  const elements: ElementSummary[] = [];
  let index = 0;
  for (const [aspect, ids] of byAspect) {
    for (const id of ids) {
      elements.push(
        el({
          id,
          aspect,
          status: STATUSES_FOR_FIXTURE[index % STATUSES_FOR_FIXTURE.length],
          title: `Element ${id}`,
          parent: parentOf.get(id) ?? null,
          relationships: relationshipsById.get(id) ?? {},
        }),
      );
      index++;
    }
  }
  return elements;
}
