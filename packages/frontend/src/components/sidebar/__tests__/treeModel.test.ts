import { describe, expect, it } from "vitest";
import {
  allNodeIds,
  ancestorsOf,
  buildAspectForest,
  flattenVisible,
  nodesById,
  pruneForestToMatches,
  withDeprecatedParentPlaceholders,
  type ElementLike,
  type TreeNode,
} from "../treeModel";

interface El extends ElementLike {
  title: string;
}

function el(id: string, aspect: string, parent: string | null, children: string[] = []): El {
  return { id, aspect, parent, children, title: id };
}

function ids(nodes: TreeNode<El>[]): string[] {
  return nodes.map((n) => n.el.id);
}

describe("buildAspectForest — roots", () => {
  it("roots are elements with no parent, sorted by id", () => {
    const elements = [el("MOD-007", "modules", null), el("MOD-003", "modules", null)];
    const forest = buildAspectForest(elements, "modules");
    expect(ids(forest)).toEqual(["MOD-003", "MOD-007"]);
    expect(forest.every((n) => n.depth === 0)).toBe(true);
  });

  it("only elements of the requested aspect are considered at all", () => {
    const elements = [el("MOD-003", "modules", null), el("SCR-001", "user_interface", null)];
    expect(ids(buildAspectForest(elements, "modules"))).toEqual(["MOD-003"]);
    expect(ids(buildAspectForest(elements, "user_interface"))).toEqual(["SCR-001"]);
  });
});

describe("buildAspectForest — children (union of `children` + reverse `parent`)", () => {
  it("resolves children via the parent's own `children` ids and via elements pointing back with `parent`, deduped and sorted, recursively", () => {
    // Mirrors the real project: MOD-003 -> MOD-006 -> COM-002.
    // MOD-006 is reachable via MOD-003.children; MOD-007 is only
    // reachable via its own `parent: MOD-003` (reverse match) — both
    // must show up as MOD-003's children.
    const elements = [
      el("MOD-003", "modules", null, ["MOD-006", "MOD-007"]),
      el("MOD-006", "modules", null),
      el("MOD-007", "modules", "MOD-003"),
      el("COM-002", "modules", "MOD-006"),
    ];
    const forest = buildAspectForest(elements, "modules");
    expect(ids(forest)).toEqual(["MOD-003"]);

    const mod003 = forest[0];
    expect(ids(mod003.children)).toEqual(["MOD-006", "MOD-007"]);

    const mod006 = mod003.children.find((n) => n.el.id === "MOD-006")!;
    expect(mod006.depth).toBe(1);
    expect(ids(mod006.children)).toEqual(["COM-002"]);
    expect(mod006.children[0].depth).toBe(2);

    const mod007 = mod003.children.find((n) => n.el.id === "MOD-007")!;
    expect(mod007.children).toEqual([]);
  });

  it("a `children` id referenced by both the array and a reverse parent match is not duplicated", () => {
    const elements = [
      el("MOD-003", "modules", null, ["MOD-006"]),
      el("MOD-006", "modules", "MOD-003"),
    ];
    const forest = buildAspectForest(elements, "modules");
    expect(ids(forest[0].children)).toEqual(["MOD-006"]);
  });
});

describe("buildAspectForest — cross-aspect parent becomes a root (deviation from the extension)", () => {
  it("an element whose parent belongs to a different aspect roots itself instead of being dropped", () => {
    const elements = [
      // Real-project shape: MOD-003 (modules) lists CA-004
      // (implementation) as a child, but CA-004's own `parent` is
      // MOD-003 too — from the "implementation" aspect's own forest,
      // MOD-003 isn't an `implementation` element, so CA-004 must root
      // itself rather than vanish (as the extension's getChildren would
      // silently do).
      el("MOD-003", "modules", null, ["CA-004"]),
      el("CA-004", "implementation", "MOD-003"),
    ];
    const implForest = buildAspectForest(elements, "implementation");
    expect(ids(implForest)).toEqual(["CA-004"]);
    expect(implForest[0].depth).toBe(0);
  });

  it("the same cross-aspect id is ignored as a child when building the *other* aspect's forest", () => {
    const elements = [
      el("MOD-003", "modules", null, ["CA-004"]),
      el("CA-004", "implementation", "MOD-003"),
    ];
    const modulesForest = buildAspectForest(elements, "modules");
    expect(ids(modulesForest)).toEqual(["MOD-003"]);
    // CA-004 lives in another aspect — ignored under modules, exactly
    // as the extension does.
    expect(modulesForest[0].children).toEqual([]);
  });
});

describe("buildAspectForest — a missing `children` id is ignored, not an error", () => {
  it("a children id that resolves to no known element is silently dropped", () => {
    const elements = [el("MOD-003", "modules", null, ["MOD-999"])];
    const forest = buildAspectForest(elements, "modules");
    expect(forest[0].children).toEqual([]);
  });
});

describe("buildAspectForest — cycle guard", () => {
  it("a two-element parent/child cycle terminates and both elements still appear exactly once", () => {
    const elements = [el("A", "modules", "B"), el("B", "modules", "A")];
    const forest = buildAspectForest(elements, "modules");
    const seen: string[] = [];
    const collect = (nodes: TreeNode<El>[]) => {
      for (const n of nodes) {
        seen.push(n.el.id);
        collect(n.children);
      }
    };
    collect(forest);
    expect(seen.sort()).toEqual(["A", "B"]);
  });

  it("a self-referencing parent doesn't loop and the element still appears", () => {
    const elements = [el("A", "modules", "A")];
    const forest = buildAspectForest(elements, "modules");
    expect(ids(forest)).toEqual(["A"]);
    expect(forest[0].children).toEqual([]);
  });
});

describe("ancestorsOf", () => {
  const elements = [
    el("MOD-003", "modules", null, ["MOD-006"]),
    el("MOD-006", "modules", "MOD-003"),
    el("COM-002", "modules", "MOD-006"),
    el("CA-004", "implementation", null),
  ];

  it("returns the parent chain, nearest ancestor first", () => {
    expect(ancestorsOf(elements, "COM-002")).toEqual(["MOD-006", "MOD-003"]);
  });

  it("returns [] for a root element", () => {
    expect(ancestorsOf(elements, "MOD-003")).toEqual([]);
  });

  it("stops the chain at a cross-aspect parent", () => {
    const withCrossAspectParent = [...elements, el("COM-999", "modules", "CA-004")];
    expect(ancestorsOf(withCrossAspectParent, "COM-999")).toEqual([]);
  });

  it("returns [] for an unknown id", () => {
    expect(ancestorsOf(elements, "NOPE")).toEqual([]);
  });

  it("cycle-guards the same way buildAspectForest does", () => {
    const cyclic = [el("A", "modules", "B"), el("B", "modules", "A")];
    expect(ancestorsOf(cyclic, "A")).toEqual(["B"]);
  });
});

describe("flattenVisible", () => {
  const elements = [
    el("MOD-003", "modules", null, ["MOD-006"]),
    el("MOD-006", "modules", "MOD-003", ["COM-002"]),
    el("COM-002", "modules", "MOD-006"),
  ];
  const forest = buildAspectForest(elements, "modules");

  it("shows only roots when nothing is expanded", () => {
    expect(ids(flattenVisible(forest, new Set()))).toEqual(["MOD-003"]);
  });

  it("descends one level per expanded id, in document order", () => {
    expect(ids(flattenVisible(forest, new Set(["MOD-003"])))).toEqual(["MOD-003", "MOD-006"]);
    expect(ids(flattenVisible(forest, new Set(["MOD-003", "MOD-006"])))).toEqual([
      "MOD-003",
      "MOD-006",
      "COM-002",
    ]);
  });

  it("allNodeIds + flattenVisible fully expands a forest", () => {
    expect(ids(flattenVisible(forest, allNodeIds(forest)))).toEqual([
      "MOD-003",
      "MOD-006",
      "COM-002",
    ]);
  });
});

describe("pruneForestToMatches", () => {
  const elements = [
    el("MOD-003", "modules", null, ["MOD-006", "MOD-007"]),
    el("MOD-006", "modules", "MOD-003", ["COM-002"]),
    el("MOD-007", "modules", "MOD-003"),
    el("COM-002", "modules", "MOD-006"),
  ];
  const forest = buildAspectForest(elements, "modules");

  it("keeps matches and their ancestors only", () => {
    const pruned = pruneForestToMatches(forest, new Set(["COM-002"]));
    expect(ids(pruned)).toEqual(["MOD-003"]);
    expect(ids(pruned[0].children)).toEqual(["MOD-006"]);
    expect(ids(pruned[0].children[0].children)).toEqual(["COM-002"]);
  });

  it("drops branches with no match anywhere in them", () => {
    const pruned = pruneForestToMatches(forest, new Set(["COM-002"]));
    // MOD-007 has no matching descendant and doesn't match itself.
    expect(pruned[0].children.some((n) => n.el.id === "MOD-007")).toBe(false);
  });
});

describe("nodesById", () => {
  it("looks up a node's structural children by id regardless of pruning", () => {
    const elements = [
      el("MOD-003", "modules", null, ["MOD-006", "MOD-007"]),
      el("MOD-006", "modules", "MOD-003", ["COM-002"]),
      el("MOD-007", "modules", "MOD-003"),
      el("COM-002", "modules", "MOD-006"),
    ];
    const forest = buildAspectForest(elements, "modules");
    const byId = nodesById(forest);
    expect(byId.get("MOD-003")!.children).toHaveLength(2);

    const pruned = pruneForestToMatches(forest, new Set(["COM-002"]));
    const prunedById = nodesById(pruned);
    // In the pruned forest MOD-003 only has one visible child (MOD-006),
    // but the *full* forest's map still reports the true count of 2.
    expect(prunedById.get("MOD-003")!.children).toHaveLength(1);
    expect(byId.get("MOD-003")!.children).toHaveLength(2);
  });
});

describe("deprecated parent placeholder", () => {
  it("shows a live child of a hidden deprecated parent under a placeholder, not at the root", () => {
    const parent = { ...el("MOD-001", "modules", null), status: "deprecated" };
    const child = el("COM-001", "modules", "MOD-001");
    const forest = buildAspectForest(
      withDeprecatedParentPlaceholders([child], [parent, child]),
      "modules",
    );
    expect(ids(forest)).toEqual(["MOD-001"]);
    expect(forest[0].el.placeholder).toBe(true);
    expect(forest[0].el.title).toBe("MOD-001");
    expect(ids(forest[0].children)).toEqual(["COM-001"]);
    expect(forest[0].children[0].el.placeholder).toBeUndefined();
  });

  it("adds nothing when the parent is already shown", () => {
    const parent = el("MOD-001", "modules", null);
    const child = el("COM-001", "modules", "MOD-001");
    expect(withDeprecatedParentPlaceholders([parent, child], [parent, child])).toHaveLength(2);
  });
});
