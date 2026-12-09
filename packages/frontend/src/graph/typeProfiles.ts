/**
 * The 11 diagram types as graph profiles on the React Flow canvas.
 *
 * @implements COM-1298 — the class type draws each node as a UML class box:
 * the catalog entry's notation (class uml-class / er er-crowsfoot) reaches the
 * profile through buildTypeProfiles, so the class and er profiles differ and the
 * box is chosen by notation per type, never by element kind.
 * @implements COM-1221 — build_type_profiles
 * @implements COM-1223 — build_type_profiles: one `GraphProfile` per catalog
 * type; timeline/gantt on a time axis, mindmap radial, pie/sankey as charts.
 */
import { getRegisteredGraphProfiles, registerGraphProfile } from "@/shell/registry";
import type { GraphProfile as ShellGraphProfile } from "@/shell/types";
import { loadDiagramCatalog } from "./diagramCatalog";
import { DEFAULT_NODE_HEIGHT, DEFAULT_NODE_WIDTH, type Point } from "./layout";
import type { GraphProfile } from "./profile";
import type { ElementSummary, GraphModel } from "./types";

const FLOW_EDGES = ["next_step", "depends_on"];
const GAP = 60;
/** Edges a type adds to the base profile's: flow for flowchart, transitions for state, messages for sequence. */
const EXTRA_EDGES: Record<string, string[]> = {
  flowchart: FLOW_EDGES,
  state: ["next_step", "triggers_on"],
  sequence: ["next_step"],
};

/** One profile per catalog type for `base` (nodes/edges/embed folding kept), id `<aspect>:<type>`. */
export function buildTypeProfiles(base: GraphProfile): (GraphProfile & { label: string })[] {
  return loadDiagramCatalog().map((t) => {
    // Lanes belong to the layered and flow drawings only.
    const positioned = t.renderer === "chart" || t.layout === "time" || t.layout === "radial";
    return {
      ...base,
      id: `${base.aspect}:${t.id}`,
      label: t.label,
      layout: t.layout,
      notation: t.notation,
      renderer: t.renderer === "chart" ? "chart" : "reactflow",
      // A flowchart always keeps the flow edges.
      edges: [...new Set([...base.edges, ...(EXTRA_EDGES[t.id] ?? [])])],
      lanes: positioned ? undefined : t.id === "sequence" ? "interacts_with" : base.lanes,
      direction: t.id === "flowchart" ? "TB" : "LR",
    };
  });
}

export function registerTypeProfiles(base: GraphProfile): void {
  buildTypeProfiles(base).forEach((p) => registerGraphProfile(p as never));
}

/** The type id of a profile `<aspect>:<type>`. */
export function typeIdOf(profile: { id: string; aspect: string }): string {
  return profile.id.slice(profile.aspect.length + 1);
}

/**
 * @implements COM-1223 — register_type_profile: the types a plugin added for
 * `base.aspect` through `registerGraphProfile` — a registered profile
 * `<aspect>:<type>` whose type is not in the catalog — drawn over `base`.
 */
export function pluginTypeProfiles(
  base: GraphProfile,
  registered: readonly ShellGraphProfile[] = getRegisteredGraphProfiles(),
): (GraphProfile & { label: string })[] {
  const catalog = new Set(loadDiagramCatalog().map((t) => `${base.aspect}:${t.id}`));
  return registered
    .filter((p) => p.aspect === base.aspect && p.id.startsWith(`${base.aspect}:`) && !catalog.has(p.id))
    .map((p) => ({ ...base, ...(p as Partial<GraphProfile>), id: p.id, label: p.label ?? typeIdOf(p) }));
}

/** @implements COM-1223 — the Editor's types for `base`: the 11 catalog types, then the plugin-added ones. */
export function editorTypeProfiles(
  base: GraphProfile,
  registered?: readonly ShellGraphProfile[],
): (GraphProfile & { label: string })[] {
  return [...buildTypeProfiles(base), ...pluginTypeProfiles(base, registered)];
}

const DATE_KEYS = ["created_at", "deployed_at", "captured_at", "planned_at"];

/** The date an element stands at on the time axis, or null when it has none. */
function dateOf(el: ElementSummary | undefined): number | null {
  const own = el as unknown as Record<string, unknown> | undefined;
  for (const key of DATE_KEYS) {
    const at = Date.parse(String(own?.[key] ?? el?.attributes?.[key] ?? ""));
    if (!Number.isNaN(at)) return at;
  }
  return null;
}

/**
 * Positions of the types that do not use the layered layout, or null for the
 * others. `time`: nodes in date order along the x axis, undated ones after
 * the dated in model order; gantt puts each on its own row. `radial`: nodes
 * on a circle around the centre.
 */
export function typePositions(
  profile: GraphProfile,
  model: GraphModel,
  elements: ElementSummary[],
): Map<string, Point> | null {
  const positions = new Map<string, Point>();
  if (profile.layout === "time") {
    const byId = new Map(elements.map((el) => [el.id, el]));
    const dated = model.nodes.map((n, i) => ({ id: n.id, at: dateOf(byId.get(n.id)), i }));
    dated.sort((a, b) => (a.at ?? Infinity) - (b.at ?? Infinity) || a.i - b.i);
    const rows = profile.id.endsWith(":gantt");
    dated.forEach((n, rank) =>
      positions.set(n.id, { x: rank * (DEFAULT_NODE_WIDTH + GAP), y: rows ? rank * (DEFAULT_NODE_HEIGHT + GAP / 2) : 0 }),
    );
    return positions;
  }
  if (profile.layout === "radial") {
    const n = model.nodes.length;
    const radius = n < 2 ? 0 : Math.max(240, (n * (DEFAULT_NODE_WIDTH + GAP)) / (2 * Math.PI));
    model.nodes.forEach((node, i) => {
      const angle = (2 * Math.PI * i) / Math.max(n, 1);
      positions.set(node.id, { x: Math.round(radius * Math.cos(angle)), y: Math.round(radius * Math.sin(angle)) });
    });
    return positions;
  }
  return null;
}

/** Pie: the count of the model's nodes per status, largest first. */
export function pieSlices(model: GraphModel): { label: string; count: number }[] {
  const counts = new Map<string, number>();
  for (const node of model.nodes) counts.set(node.status || "—", (counts.get(node.status || "—") ?? 0) + 1);
  return [...counts].map(([label, count]) => ({ label, count })).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
}

/** Sankey: the count of the model's edges between element type groups. */
export function sankeyFlows(model: GraphModel): { source: string; target: string; count: number }[] {
  const typeOf = new Map(model.nodes.map((n) => [n.id, n.element_type]));
  const counts = new Map<string, { source: string; target: string; count: number }>();
  for (const edge of model.edges) {
    const source = typeOf.get(edge.source);
    const target = typeOf.get(edge.target);
    if (!source || !target) continue;
    const key = `${source} ${target}`;
    const flow = counts.get(key) ?? { source, target, count: 0 };
    flow.count++;
    counts.set(key, flow);
  }
  return [...counts.values()].sort((a, b) => b.count - a.count);
}
