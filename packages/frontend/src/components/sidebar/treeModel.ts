/**
 * treeModel.ts — pure tree-building logic behind the web sidebar's Reqs
 * tree (`ElementTree.tsx`). Mirrors the VS Code extension's
 * `SpecTreeProvider.getChildren` (`packages/vscode-extension/src/
 * extension.ts` ~L3701-3790): under an aspect, only *root* elements of
 * that aspect are shown; an element expands into its own children
 * (`el.children`, resolved among elements of the *same* aspect) instead
 * of every element of the aspect sitting in one flat list — the owner's
 * defect report: "in the modules aspect, individual components end up for
 * some reason at the same level (in the same list) as the modules themselves."
 *
 * One deliberate deviation from the extension, called out explicitly
 * because it changes end-user-visible behavior: the extension's
 * `getChildren` filters root elements with `!el.parent` and silently
 * *drops* any element whose parent id doesn't resolve to another
 * element of the same aspect (e.g. a cross-aspect parent, such as a
 * `CA-*` code artifact under `implementation` whose `parent` is a
 * `MOD-*` module in a different aspect). The web tree must never make an
 * element disappear, so here an element roots *itself* whenever its
 * parent is empty *or* isn't an element of the same aspect (missing
 * entirely, or that id exists but in a different aspect).
 *
 * A second case the extension's recursive `getChildren` never has to
 * face on real data but which malformed data could produce: a
 * parent/child cycle within one aspect. `buildAspectForest` guards
 * against it by placing every element at most once, anywhere in the
 * forest — a cycle terminates instead of recursing forever, and
 * whichever element in the cycle isn't reachable from a real root still
 * shows up (as an extra root of its own) instead of vanishing.
 *
 * No React, no DOM beyond the guarded `localStorage` access in
 * `loadExpandedNodes`/`saveExpandedNodes` (same pattern as
 * `sidebar/model.ts`'s own `loadTreeFilter`/`saveTreeFilter`) —
 * everything else here is plain data in, data out, unit-testable with
 * plain `vitest run`.
 */

export interface ElementLike {
  id: string;
  aspect: string;
  parent?: string | null;
  children?: string[] | null;
  element_type?: string;
  attributes?: { kind?: string; archived?: boolean } | null;
  /** Set on a greyed stand-in for a hidden deprecated parent. */
  placeholder?: boolean;
}

/**
 * @implements COM-1306.place_under_hidden_parent — a live child of a hidden
 * deprecated parent is shown under a placeholder carrying the parent's
 * title instead of at the root. Returns `visible` plus one `placeholder:
 * true` copy of every hidden same-aspect ancestor of a visible element;
 * a placeholder is never a live element (the caller renders it greyed and
 * non-selectable).
 */
export function withDeprecatedParentPlaceholders<T extends ElementLike>(
  visible: T[],
  all: T[],
): T[] {
  const shown = new Set(visible.map((e) => e.id));
  const byId = new Map(all.map((e) => [e.id, e]));
  const out = [...visible];
  for (let i = 0; i < out.length; i++) {
    const parent = out[i].parent ? byId.get(out[i].parent as string) : undefined;
    if (!parent || shown.has(parent.id) || parent.aspect !== out[i].aspect) continue;
    shown.add(parent.id);
    out.push({ ...parent, placeholder: true });
  }
  return out;
}

const HOST_KINDS = ["dev", "test", "prod"];

/**
 * @implements REQ-086 — group `host` elements as hosts → dev / test / prod
 * (by their `kind` attribute) under the implementation aspect. The two
 * group levels are synthetic nodes (ids `hosts`, `hosts:<kind>`).
 */
function groupHosts<T extends ElementLike>(forest: TreeNode<T>[]): TreeNode<T>[] {
  const isHost = (n: TreeNode<T>) => n.el.element_type === "host";
  const hosts = forest.filter(isHost);
  if (hosts.length === 0) return forest;
  const group = (id: string, title: string, depth: number) =>
    ({ id, title, aspect: "implementation", status: "draft", element_type: "group" }) as unknown as T & { title: string };
  const kinds = HOST_KINDS.map((k) => {
    const members = hosts.filter((h) => h.el.attributes?.kind === k);
    return {
      el: group(`hosts:${k}`, k, 1),
      children: members.map((m) => ({ ...m, depth: 2 })),
      depth: 1,
    } as TreeNode<T>;
  });
  const root: TreeNode<T> = { el: group("hosts", "hosts", 0), children: kinds, depth: 0 };
  return [...forest.filter((n) => !isHost(n)), root];
}

export interface TreeNode<T extends ElementLike = ElementLike> {
  el: T;
  children: TreeNode<T>[];
  depth: number;
}

function byIdAsc(a: { id: string }, b: { id: string }): number {
  return a.id.localeCompare(b.id);
}

/**
 * Build the forest of root nodes for one aspect. Every element of
 * `aspect` appears exactly once in the returned forest (see the module
 * docstring's root/cycle notes) — nothing is ever silently dropped.
 */
export function buildAspectForest<T extends ElementLike>(
  elements: T[],
  aspect: string,
): TreeNode<T>[] {
  const aspectEls = elements.filter((e) => (e.aspect || "unknown") === aspect);
  const byId = new Map<string, T>();
  for (const e of aspectEls) byId.set(e.id, e);

  const visited = new Set<string>();

  // Children of `el` = union of `el.children` ids that resolve to an
  // element of this same aspect, and elements of this aspect whose
  // `parent` points back at `el` — deduped, sorted by id. A `children`
  // id that doesn't resolve here (wrong aspect, or no such element at
  // all) is silently ignored, same as the extension's own `.find(...)`
  // returning `undefined`.
  function childIdsOf(el: T): string[] {
    const fromChildren = (el.children ?? []).filter((cid) => byId.has(cid));
    const fromParentRefs = aspectEls.filter((e) => e.parent === el.id).map((e) => e.id);
    return Array.from(new Set([...fromChildren, ...fromParentRefs])).sort((a, b) =>
      a.localeCompare(b),
    );
  }

  function buildNode(el: T, depth: number): TreeNode<T> {
    visited.add(el.id);
    const children: TreeNode<T>[] = [];
    for (const cid of childIdsOf(el)) {
      if (visited.has(cid)) continue; // cycle guard / diamond de-dup: place each id once
      const child = byId.get(cid);
      if (!child) continue;
      children.push(buildNode(child, depth + 1));
    }
    return { el, children, depth };
  }

  // Root = no parent, or a parent that isn't an element of this same
  // aspect (deliberate deviation from the extension — see module
  // docstring).
  const isRoot = (el: T): boolean => !el.parent || !byId.has(el.parent);

  const forest: TreeNode<T>[] = [];
  for (const el of aspectEls.filter(isRoot).sort(byIdAsc)) {
    if (!visited.has(el.id)) forest.push(buildNode(el, 0));
  }
  // Sweep: anything still unvisited only got there via a same-aspect
  // parent/child cycle with no reachable entry point — surface it as an
  // extra root rather than dropping it (see module docstring).
  for (const el of aspectEls.filter((e) => !visited.has(e.id)).sort(byIdAsc)) {
    if (!visited.has(el.id)) forest.push(buildNode(el, 0));
  }
  return aspect === "implementation" ? groupHosts(forest) : forest;
}

/**
 * The chain of ancestor ids for `id`, nearest parent first, walking only
 * through parents that are elements of the *same* aspect (a cross-aspect
 * or missing parent ends the chain, matching `buildAspectForest`'s root
 * rule). Cycle-guarded the same way `buildAspectForest` is. Returns `[]`
 * for an unknown id or a root element.
 */
export function ancestorsOf<T extends ElementLike>(elements: T[], id: string): string[] {
  const byId = new Map<string, T>();
  for (const e of elements) byId.set(e.id, e);
  const start = byId.get(id);
  if (!start) return [];
  const aspect = start.aspect;
  const chain: string[] = [];
  const seen = new Set<string>([id]);
  let current: T = start;
  while (current.parent) {
    const parent = byId.get(current.parent);
    if (!parent || parent.aspect !== aspect) break;
    if (seen.has(parent.id)) break; // cycle guard
    chain.push(parent.id);
    seen.add(parent.id);
    current = parent;
  }
  return chain;
}

/**
 * Flatten a forest into the rows to actually render, in document order,
 * descending into a node's children only when its id is in
 * `expandedIds`. Used both for plain browsing (`expandedIds` = the
 * user's node expand-state) and for the filtered view (the caller passes
 * every kept node's id, e.g. via `allNodeIds`, so a pruned forest renders
 * fully open — "the matching subtree auto-expanded").
 */
export function flattenVisible<T extends ElementLike>(
  forest: TreeNode<T>[],
  expandedIds: Set<string>,
): TreeNode<T>[] {
  const out: TreeNode<T>[] = [];
  const visit = (nodes: TreeNode<T>[]) => {
    for (const node of nodes) {
      out.push(node);
      if (node.children.length > 0 && expandedIds.has(node.el.id)) {
        visit(node.children);
      }
    }
  };
  visit(forest);
  return out;
}

/**
 * Prune a forest down to nodes in `matchIds` plus their ancestors (the
 * filter input's "matching elements PLUS their ancestors" contract) —
 * a non-matching node that isn't an ancestor of a match is left out,
 * including non-matching descendants of a match.
 */
export function pruneForestToMatches<T extends ElementLike>(
  forest: TreeNode<T>[],
  matchIds: Set<string>,
): TreeNode<T>[] {
  const prune = (nodes: TreeNode<T>[]): TreeNode<T>[] => {
    const out: TreeNode<T>[] = [];
    for (const node of nodes) {
      const children = prune(node.children);
      if (matchIds.has(node.el.id) || children.length > 0) {
        out.push({ el: node.el, depth: node.depth, children });
      }
    }
    return out;
  };
  return prune(forest);
}

/** Every element id present anywhere in a forest — used to force a
 * pruned (filtered) forest fully open when flattening it. */
export function allNodeIds<T extends ElementLike>(forest: TreeNode<T>[]): Set<string> {
  const out = new Set<string>();
  const visit = (nodes: TreeNode<T>[]) => {
    for (const node of nodes) {
      out.add(node.el.id);
      visit(node.children);
    }
  };
  visit(forest);
  return out;
}

/** Every node of a forest, keyed by element id, ignoring expand state —
 * lets a caller look up a node's *structural* child count (e.g. for the
 * "(N)" badge) even when it's currently rendering a pruned/filtered
 * forest whose own `children` arrays have been cut down. */
export function nodesById<T extends ElementLike>(forest: TreeNode<T>[]): Map<string, TreeNode<T>> {
  const out = new Map<string, TreeNode<T>>();
  const visit = (nodes: TreeNode<T>[]) => {
    for (const node of nodes) {
      out.set(node.el.id, node);
      visit(node.children);
    }
  };
  visit(forest);
  return out;
}

// ── Node expand-state persistence (mirrors sidebar/model.ts's own
// guarded localStorage helpers, e.g. loadTreeFilter/saveTreeFilter) ──

export const TREE_EXPANDED_NODES_STORAGE_KEY = "specEditor.treeExpandedNodes";

/** SSR-safe read of the persisted node expand-state; never throws. */
export function loadExpandedNodes(): Set<string> {
  if (typeof window === "undefined") return new Set();
  try {
    const raw = window.localStorage.getItem(TREE_EXPANDED_NODES_STORAGE_KEY);
    if (!raw) return new Set();
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return new Set();
    return new Set(parsed.filter((v): v is string => typeof v === "string"));
  } catch {
    return new Set();
  }
}

/** SSR-safe persist of the node expand-state; silently no-ops if storage
 * is unavailable. */
export function saveExpandedNodes(ids: Set<string>): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(TREE_EXPANDED_NODES_STORAGE_KEY, JSON.stringify([...ids]));
  } catch {
    // no-op
  }
}

// ── Aspect-group expand-state persistence — the web twin of the VS Code
// extension's `SpecTreeProvider._saveExpandedState` (`specEditor.
// expandedAspects` in workspaceState): the set of open aspect groups is
// written on every expand/collapse and read back on the next load; an
// empty saved set means "nothing saved", as there. ──

export const TREE_EXPANDED_ASPECTS_STORAGE_KEY = "specEditor.treeExpandedAspects";

/** SSR-safe read of the persisted open aspect groups; never throws. */
export function loadExpandedAspects(): Set<string> {
  if (typeof window === "undefined") return new Set();
  try {
    const raw = window.localStorage.getItem(TREE_EXPANDED_ASPECTS_STORAGE_KEY);
    if (!raw) return new Set();
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return new Set();
    return new Set(parsed.filter((v): v is string => typeof v === "string"));
  } catch {
    return new Set();
  }
}

/** SSR-safe persist of the open aspect groups; silently no-ops if storage
 * is unavailable. */
export function saveExpandedAspects(aspects: Set<string>): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(TREE_EXPANDED_ASPECTS_STORAGE_KEY, JSON.stringify([...aspects]));
  } catch {
    // no-op
  }
}
