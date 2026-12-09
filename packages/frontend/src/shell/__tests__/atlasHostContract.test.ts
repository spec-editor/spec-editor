/** @implements REQ-164 — atlas host contract: every mandatory member is a function. */
import { afterEach, describe, expect, it, vi } from "vitest";
import { createAtlasHost, HOST_SNAPSHOT_SCHEMA_VERSION, loadCoverage, loadElementWithHistory, loadSnapshot, SERVED_SNAPSHOT_SCHEMA_VERSION, setAtlasEditMode } from "../atlasHost";
import { fetchElementTree, invalidateElementList } from "@/mcp/elementList";

it("loads creation and last model change, excluding code and discussion events", async () => {
  const stamps = {
    asc: { ts: "2026-10-01T10:00:00Z", agent: "analytic-1" },
    desc: { ts: "2026-10-02T10:00:00Z", agent: "coder-1" },
  };
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({ id: "MOD-1", text: "body", frontMatter: { title: "Checkout" }, provenance: null }) })));
  const callToolJson = vi.fn(async (_tool: string, args: Record<string, unknown>) => {
    expect(args.element).toBe("MOD-1");
    expect(args.kinds).toEqual(["element/changed"]);
    return { events: [stamps.desc, stamps.asc], truncated: false };
  });
  try {
    const detail = await loadElementWithHistory({ callToolJson } as never, "MOD-1");
    expect(detail.content).toBe("body");
    expect(detail.frontmatter).toEqual({ title: "Checkout" });
    expect(detail.provenance).toEqual({ created: stamps.asc, changed: stamps.desc });
    expect(callToolJson).toHaveBeenCalledTimes(1);
  } finally {
    vi.unstubAllGlobals();
  }
});

/** @implements REQ-099 — another element's change does not repeat the history read. */
it("reads an element's history again only after a change that names it", async () => {
  const handlers: Record<string, (e: unknown) => void> = {};
  class FakeEventSource {
    addEventListener(type: string, handler: (e: unknown) => void) { handlers[type] = handler; }
    close() {}
  }
  const served = { schemaVersion: SERVED_SNAPSHOT_SCHEMA_VERSION, revision: "1", sourcePath: "p", projectName: "p", elements: [], relationships: [], operationEvents: [], codeLocations: [] };
  vi.stubGlobal("EventSource", FakeEventSource);
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => served })));
  const callToolJson = vi.fn(async () => ({ events: [{ ts: "2026-10-01T10:00:00Z", agent: "analytic-1" }], truncated: false }));
  try {
    const host = createAtlasHost({ callToolJson } as never);
    const stop = host.subscribe!(() => {});
    const event = (type: string, data: unknown) => handlers[type]({ data: JSON.stringify(data) });
    await host.loadElement("MOD-1");
    event("patch", { revision: 2, ops: [{ op: "upsert", id: "SRC-BUG-1", aspect: "sources" }] });
    event("reload", { revision: 3, reason: "relationship/added" });
    await host.loadElement("MOD-1");
    expect(callToolJson).toHaveBeenCalledTimes(1);
    event("patch", { revision: 4, ops: [{ op: "upsert", id: "MOD-1", aspect: "modules" }] });
    await host.loadElement("MOD-1");
    expect(callToolJson).toHaveBeenCalledTimes(2);
    event("reload", { revision: 5, reason: "project/switched" });
    await host.loadElement("MOD-1");
    expect(callToolJson).toHaveBeenCalledTimes(3);
    stop();
  } finally {
    vi.unstubAllGlobals();
  }
});

it("shares the shell element list when loading coverage for an aspect", async () => {
  invalidateElementList();
  const callToolJson = vi.fn(async (name: string) => {
    if (name === "list_all_elements") return { elements: [
      { id: "SRC-001", aspect: "sources" }, { id: "REQ-001", aspect: "requirements" },
    ] };
    if (name === "coverage_divergence") return { missing: [] };
    if (name === "element_attributes") return { attributes: { "SRC-001": { acceptance: [{}] } } };
    throw new Error(`Unexpected tool ${name}`);
  });
  const client = { callToolJson } as never;
  try {
    await fetchElementTree(client);
    const coverage = await loadCoverage(client, "sources");
    expect(coverage.acceptance_counts).toEqual({ "SRC-001": 1 });
    expect(callToolJson.mock.calls.filter(([name]) => name === "list_all_elements")).toHaveLength(1);
    expect(callToolJson).toHaveBeenCalledWith("element_attributes", { element_ids: ["SRC-001"] });
  } finally {
    invalidateElementList();
  }
});

describe("atlas host contract", () => {
  const host = createAtlasHost({ callToolJson: async () => ({}) } as never);
  it("provides the mandatory members as functions", () => {
    expect(typeof host.loadSnapshot).toBe("function");
    expect(typeof host.loadElement).toBe("function");
  });
  it("keeps the editing port stable across mode changes", () => {
    setAtlasEditMode(false);
    const port = host.editing;
    expect(typeof port?.loadPins).toBe("function");
    setAtlasEditMode(true);
    expect(host.editing).toBe(port);
  });
  it("provides the optional capabilities", () => {
    setAtlasEditMode(true);
    expect(typeof host.subscribe).toBe("function");
    expect(typeof host.loadCoverage).toBe("function");
    expect(typeof host.reportMetrics).toBe("function");
    expect(Array.isArray(host.overlays)).toBe(true);
    for (const m of ["allocateId", "writeElement", "deleteElement", "addRelationship", "removeRelationship"] as const)
      expect(typeof host.editing?.[m]).toBe("function");
    expect(typeof host.speech).toBe("object");
  });
});

/** @implements REQ-174 — envelope/inner versions and code-location availability mapping. */
describe("loadSnapshot envelope", () => {
  const flat = {
    schemaVersion: 1,
    revision: 7,
    operationEvents: [],
    elements: [{ id: "A-1", sourcePath: "a.md", projection: { k: 1 } }, { id: "A-2" }],
    codeLocations: [
      { elementId: "A-1", path: "src/a.py", line: 3, availability: "present" },
      { elementId: "A-1", path: "src/gone.py", line: null, availability: "missing" },
      { elementId: "A-2", path: "src/b.py", line: 9 },
    ],
  };
  afterEach(() => vi.unstubAllGlobals());
  const load = () => {
    vi.stubGlobal("fetch", async () => ({ ok: true, json: async () => flat }));
    return loadSnapshot();
  };

  it("uses the contract version 2 for the envelope and the served version 1 inside", async () => {
    const out = await load();
    expect(out.schemaVersion, `envelope ${out.schemaVersion} != HOST_SNAPSHOT_SCHEMA_VERSION ${HOST_SNAPSHOT_SCHEMA_VERSION}`).toBe(2);
    expect(out.snapshot.schemaVersion, `inner ${out.snapshot.schemaVersion} != SERVED_SNAPSHOT_SCHEMA_VERSION ${SERVED_SNAPSHOT_SCHEMA_VERSION}`).toBe(1);
    expect(HOST_SNAPSHOT_SCHEMA_VERSION).toBe(2);
    expect(SERVED_SNAPSHOT_SCHEMA_VERSION).toBe(1);
  });

  it("code location availability passes through; absent becomes unverified", async () => {
    const out = await load();
    const [a1, a2] = out.elements as unknown as Array<{ codeLocations: Array<Record<string, unknown>> }>;
    expect(a1.codeLocations.map((l) => l.availability)).toEqual(["present", "missing"]);
    expect(a2.codeLocations[0].availability).toBe("unverified");
    expect(a1.codeLocations[0]).toMatchObject({ path: "src/a.py", startLine: 3, endLine: 3 });
    expect(a1.codeLocations[1]).toMatchObject({ path: "src/gone.py", startLine: null, endLine: null });
  });
});

/** @implements REQ-233 — traces show requirements traceability from the host snapshot. */
describe("snapshot traces catalogue", () => {
  afterEach(() => vi.unstubAllGlobals());
  const flat = {
    schemaVersion: 1, revision: "rev-1", sourcePath: "/project/source", projectName: "Project",
    elements: [{ id: "REQ-1", aspect: "requirements" }, { id: "MOD-1", aspect: "modules" }, { id: "MOD-2", aspect: "modules" }],
    relationships: [
      { id: "R1", source: "MOD-1", target: "REQ-1", relationshipType: "implements" },
      { id: "R9", source: "MOD-2", target: "REQ-1", relationshipType: "interacts_with" },
    ],
    codeLocations: [{ elementId: "MOD-1", path: "a.py", line: 1 }],
    operationEvents: [{ elementId: "MOD-2", operation: "save" }],
  };

  it("builds linked paths from relationships and ignores run-time events", async () => {
    const fetch = vi.fn(async () => ({ ok: true, json: async () => flat }));
    vi.stubGlobal("fetch", fetch);
    const host = createAtlasHost({ callToolJson: vi.fn() } as never);
    const catalog = await host.loadPrepared!();
    expect(catalog.fixtures[0].validation.view).toMatchObject({
      id: "host-requirements-traces",
      traces: { anchorIds: ["MOD-1", "REQ-1"], paths: [{ id: "trace-MOD-1", elementIds: ["MOD-1", "REQ-1"], relationshipIds: ["R1"] }, { id: "trace-REQ-1" }] },
    });
  });

  it("follows the element in the URL", async () => {
    vi.stubGlobal("fetch", async () => ({ ok: true, json: async () => flat }));
    vi.stubGlobal("window", { location: { search: "?element=REQ-1" } });
    const host = createAtlasHost({ callToolJson: vi.fn() } as never);
    const view = (await host.loadPrepared!()).fixtures[0].validation.view as { traces?: { anchorIds: string[] } };
    expect(view.traces?.anchorIds).toEqual(["REQ-1"]);
  });

  it("passes only matching chains as anchors when the tree filter has no selected element", async () => {
    vi.stubGlobal("fetch", async () => ({ ok: true, json: async () => ({ ...flat,
      elements: [...flat.elements, { id: "REQ-2", aspect: "requirements" }],
      relationships: [flat.relationships[0], { id: "R2", source: "MOD-2", target: "REQ-2", relationshipType: "implements" }],
    }) }));
    const catalog = await createAtlasHost({ callToolJson: vi.fn() } as never).loadPrepared!(undefined, { element: null, aspect: null, filter: "MOD-1" });
    const view = catalog.fixtures[0].validation.view as unknown as { traces: { anchorIds: string[] }; scope: { elementIds: string[] } };
    expect(view.traces.anchorIds).toEqual(["MOD-1", "REQ-1"]);
    expect(view.scope.elementIds.sort()).toEqual(["MOD-1", "REQ-1"]);
  });

  it("lays each path out as a walk Atlas validates: record i joins elements i and i+1", async () => {
    const rels = [
      { id: "R1", source: "MOD-1", target: "REQ-1", relationshipType: "implements" },
      { id: "R2", source: "MOD-2", target: "MOD-1", relationshipType: "tested_by" },
    ];
    vi.stubGlobal("fetch", async () => ({ ok: true, json: async () => ({ ...flat, relationships: rels }) }));
    vi.stubGlobal("window", { location: { search: "?element=MOD-1" } });
    const host = createAtlasHost({ callToolJson: vi.fn() } as never);
    const view = (await host.loadPrepared!()).fixtures[0].validation.view as { traces?: { paths: Array<{ elementIds: string[]; relationshipIds: string[] }> } };
    expect(view.traces?.paths[0]).toMatchObject({ elementIds: ["MOD-1", "REQ-1", "MOD-1", "MOD-2"], relationshipIds: ["R1", "R1", "R2"] });
  });

  /** @implements WID-127 */
  it("continues a path from the component to its code and tests", async () => {
    const rels = [
      { id: "R1", source: "IMP-1", target: "MOD-1", relationshipType: "implements" },
      { id: "R2", source: "IMP-1", target: "TC-1", relationshipType: "tested_by" },
    ];
    const elements = [...(flat.elements as object[]), { id: "IMP-1", aspect: "implementation" }, { id: "TC-1", aspect: "tests" }];
    vi.stubGlobal("fetch", async () => ({ ok: true, json: async () => ({ ...flat, elements, relationships: rels }) }));
    vi.stubGlobal("window", { location: { search: "?element=MOD-1" } });
    const host = createAtlasHost({ callToolJson: vi.fn() } as never);
    const view = (await host.loadPrepared!()).fixtures[0].validation.view as { traces?: { paths: Array<{ elementIds: string[]; completeness: string }> } };
    expect(view.traces?.paths[0].elementIds).toEqual(["MOD-1", "IMP-1", "TC-1"]);
    expect(view.traces?.paths[0].completeness).toBe("complete");
  });

  /** @implements REQ-255 */
  it("treats an aspect name in element as that aspect", async () => {
    vi.stubGlobal("fetch", async () => ({ ok: true, json: async () => flat }));
    vi.stubGlobal("window", { location: { search: "?element=modules" } });
    const host = createAtlasHost({ callToolJson: vi.fn() } as never);
    const view = (await host.loadPrepared!()).fixtures[0].validation.view as unknown as { title: string; traces?: { anchorIds: string[] } };
    expect(view.traces?.anchorIds).toEqual(["MOD-1"]);
    expect(view.title).toBe("modules");
  });

  /** @implements REQ-256 — design links stay off the Traces canvas, which keeps the graph readable. */
  it("draws only trace links", async () => {
    vi.stubGlobal("fetch", async () => ({ ok: true, json: async () => flat }));
    const host = createAtlasHost({ callToolJson: vi.fn() } as never);
    const view = (await host.loadPrepared!()).fixtures[0].validation.view as unknown as { scope: { relationshipIds: string[] } };
    expect(view.scope.relationshipIds).toEqual(["R1"]);
  });

  it("supplies no view when nothing is linked", async () => {
    vi.stubGlobal("fetch", async () => ({ ok: true, json: async () => ({ ...flat, relationships: [] }) }));
    const host = createAtlasHost({ callToolJson: vi.fn() } as never);
    expect((await host.loadPrepared!()).fixtures).toEqual([]);
  });
});
