/**
 * views/interaction/interactionModel.ts — pure model of the design × dynamic
 * «Interaction» view: URL state (`lanes`, `scenario`, `hops`, `rel`), the
 * ordered steps of a scenario, the link rule and the Mermaid sequence source.
 *
 * @implements WID-012
 */

import { chainOrder } from "../../graph/chainOrder";

export interface ModelElement {
  id: string;
  title: string;
  aspect: string;
  element_type: string;
  status?: string;
  archived?: boolean;
  attributes?: { archived?: boolean } | null;
  children?: string[];
  relationships?: Record<string, { target?: string; role?: string }[]>;
}

/** @implements REQ-023 — selectable scenarios omit archived/deprecated records. */
export function eligibleScenarios(elements: ModelElement[], showArchive = false): ModelElement[] {
  return elements.filter((e) => e.aspect === "user_scenarios" && e.element_type !== "step" &&
    (showArchive || (e.status !== "deprecated" && e.status !== "archived" && e.archived !== true && e.attributes?.archived !== true)));
}

export interface LinkRule {
  maxHops: number;
  relTypes: string[];
}

export interface InteractionState {
  lanes: string[];
  scenario: string | null;
  rule: LinkRule;
}

export const DEFAULT_RULE: LinkRule = { maxHops: 1, relTypes: ["interacts_with"] };

const csv = (v: string | null) => (v ? v.split(",").filter(Boolean) : []);

export function parseInteractionParams(search: string): InteractionState {
  const p = new URLSearchParams(search);
  const hops = p.get("hops") === null ? NaN : Number(p.get("hops"));
  const rel = csv(p.get("rel"));
  return {
    lanes: csv(p.get("lanes")),
    scenario: p.get("scenario") || null,
    rule: {
      maxHops: Number.isInteger(hops) && hops >= 0 ? hops : DEFAULT_RULE.maxHops,
      relTypes: rel.length ? rel : DEFAULT_RULE.relTypes,
    },
  };
}

/** Writes the state onto `currentSearch`, leaving every other param (time,
 * media, element, window) untouched. */
export function serializeInteractionParams(state: InteractionState, currentSearch: string): string {
  const p = new URLSearchParams(currentSearch);
  const set = (k: string, v: string | null) => (v ? p.set(k, v) : p.delete(k));
  set("lanes", state.lanes.join(","));
  set("scenario", state.scenario);
  p.set("hops", String(state.rule.maxHops));
  set("rel", state.rule.relTypes.join(","));
  const s = p.toString();
  return s ? `?${s}` : "";
}

export interface StepBranch {
  target: string;
  /** Branch label: the relationship `role`; "" when the role is empty or a default one. */
  label: string;
}

/** Roles a `next_step` link carries when no branch label was given: the type's
 * own name (the Editor) and the `add_relationship` default. */
const UNLABELLED_ROLES = new Set(["", "next_step", "relates_to"]);

/** @implements COM-1106 — the outgoing `next_step` links of a step to steps of
 * `inSet`, one per target, ordered by role label, then by id. */
export function stepBranches(step: ModelElement, inSet: Set<string>): StepBranch[] {
  const branches = new Map<string, StepBranch>();
  for (const r of step.relationships?.next_step ?? []) {
    const target = r.target ?? "";
    if (!inSet.has(target) || branches.has(target)) continue;
    branches.set(target, { target, label: UNLABELLED_ROLES.has(r.role ?? "") ? "" : r.role! });
  }
  const cmp = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);
  return [...branches.values()].sort((a, b) => cmp(a.label, b.label) || cmp(a.target, b.target));
}

/** Ordered `step` children of a scenario: the shared chainOrder over the
 * next_step branches (none without next_step links).
 *
 * @implements COM-1106 */
export function scenarioStepList(scenario: ModelElement, byId: Map<string, ModelElement>): ModelElement[] {
  const kids = (scenario.children ?? []).map((id) => byId.get(id)).filter((e): e is ModelElement => !!e && e.element_type === "step");
  const inSet = new Set(kids.map((k) => k.id));
  const next = (e: ModelElement) => stepBranches(e, inSet).map((b) => b.target);
  const pointed = new Set(kids.flatMap(next));
  // @implements CON-030 — steps tied to the scenario only by includes/consists_of are unordered
  return chainOrder(kids, next).filter((k) => pointed.has(k.id) || next(k).length > 0);
}

/** Lanes a step is linked to: within `maxHops` over links of the counted
 * relationship types (either direction). Returned in lane order. */
export function linkedLanes(stepId: string, lanes: string[], elements: ModelElement[], rule: LinkRule): string[] {
  const reach = linkedElementIds(stepId, elements, rule);
  return lanes.filter((l) => reach.has(l));
}

/** @implements CON-029 — lanes when none are chosen: every element the steps
 * reach under the rule, in step order, excluding the steps and the scenario. */
export function defaultLanes(scenarioId: string, steps: ModelElement[], elements: ModelElement[], rule: LinkRule): string[] {
  const skip = new Set([...steps.map((st) => st.id), scenarioId]);
  const out: string[] = [];
  for (const st of steps)
    for (const id of linkedElementIds(st.id, elements, rule)) if (!skip.has(id) && !out.includes(id)) out.push(id);
  return out;
}

/** The step itself plus every element within `maxHops` of it over the counted
 * relationship types (CON-029), either direction. */
export function linkedElementIds(stepId: string, elements: ModelElement[], rule: LinkRule): Set<string> {
  const counted = new Set(rule.relTypes);
  const adj = new Map<string, Set<string>>();
  const edge = (a: string, b: string) => {
    if (!adj.has(a)) adj.set(a, new Set());
    adj.get(a)!.add(b);
  };
  for (const e of elements) {
    for (const [type, links] of Object.entries(e.relationships ?? {})) {
      if (!counted.has(type)) continue;
      for (const l of links) {
        if (!l.target) continue;
        edge(e.id, l.target);
        edge(l.target, e.id);
      }
    }
  }
  const dist = new Map<string, number>([[stepId, 0]]);
  let frontier = [stepId];
  for (let hop = 1; hop <= rule.maxHops && frontier.length; hop++) {
    const nextFrontier: string[] = [];
    for (const id of frontier)
      for (const n of adj.get(id) ?? []) {
        if (dist.has(n)) continue;
        dist.set(n, hop);
        nextFrontier.push(n);
      }
    frontier = nextFrontier;
  }
  return new Set(dist.keys());
}

export interface OperationEvent {
  element_id: string;
  ts: string;
  run_id?: string | null;
}

export interface StepActivity {
  count: number;
  last: string;
}

/** @implements CON-041 — a step happened when an event of an element linked to
 * it by the link rule exists; @implements CON-042 — count and last time. */
export function stepActivity(
  steps: ModelElement[],
  events: OperationEvent[],
  elements: ModelElement[],
  rule: LinkRule,
): Map<string, StepActivity> {
  const out = new Map<string, StepActivity>();
  for (const step of steps) {
    const reach = linkedElementIds(step.id, elements, rule);
    let count = 0;
    let last = "";
    for (const ev of events) {
      if (!reach.has(ev.element_id)) continue;
      count++;
      if (ev.ts > last) last = ev.ts;
    }
    if (count) out.set(step.id, { count, last });
  }
  return out;
}

/** @implements REQ-191 — prefer a drawable default, including events in Run.
 * Remembered empty scenarios must not make a fresh visit empty again. */
export function chooseDefaultScenario(
  scenarios: ModelElement[],
  elements: ModelElement[],
  rule: LinkRule,
  remembered: string | null,
  events?: OperationEvent[],
): ModelElement | undefined {
  const byId = new Map(elements.map((element) => [element.id, element]));
  // Storage traversal order depends on the directory layout; keep defaults stable.
  const ordered = [...scenarios].sort((a, b) => a.id.localeCompare(b.id, "en", { numeric: true }));
  const drawable = (scenario: ModelElement) => {
    const steps = scenarioStepList(scenario, byId);
    const lanes = defaultLanes(scenario.id, steps, elements, rule).filter((id) => byId.has(id));
    const activity = events ? stepActivity(steps, events, elements, rule) : undefined;
    return steps.some((step) => (!activity || activity.has(step.id)) && linkedLanes(step.id, lanes, elements, rule).length > 0);
  };
  const last = scenarios.find((scenario) => scenario.id === remembered);
  return (last && drawable(last) ? last : undefined) ?? ordered.find(drawable) ??
    ordered.find((scenario) => scenarioStepList(scenario, byId).length > 0) ?? ordered[0];
}

/** Observation window (`7d`, `24h`, `30m`) as an ISO lower bound; null when unparsable. */
export function windowSince(window: string, now = Date.now()): string | null {
  const m = /^(\d+)([mhdw])$/.exec(window);
  if (!m) return null;
  const unit = { m: 60_000, h: 3_600_000, d: 86_400_000, w: 604_800_000 }[m[2] as "m" | "h" | "d" | "w"];
  return new Date(now - Number(m[1]) * unit).toISOString();
}

const clean = (s: string) => s.replace(/["#;:\n]/g, " ").trim();

/** Mermaid sequence diagram: lanes are participants, each step is a message
 * from its first linked lane to the others (a note when it has only one).
 * @implements CON-063 — messages numbered 1..n in the steps' next_step order
 * @implements COM-1106 — build_sequence_source: the branches of a step with
 * more than one `next_step` are `alt` fragments labelled with the branch
 * label, an unlabelled branch is an `opt`; with `fragments` off the branches
 * are listed in a note instead. */
export function buildSequenceSource(
  lanes: ModelElement[],
  steps: ModelElement[],
  elements: ModelElement[],
  rule: LinkRule,
  activity?: Map<string, StepActivity>,
  fragments = true,
): string {
  const ids = lanes.map((l) => l.id);
  const alias = (id: string) => `L${ids.indexOf(id)}`;
  const out = ["sequenceDiagram"];
  lanes.forEach((l, i) => out.push(`  participant L${i} as ${clean(`${l.id} ${l.title}`)}`));
  const byId = new Map(steps.map((st) => [st.id, st]));
  const inSet = new Set(byId.keys());
  const seen = new Set<string>();
  let n = 0;
  /** Lines of `step` and of the steps it leads to, depth-first: the chainOrder order. */
  const walk = (step: ModelElement, pad: string): string[] => {
    if (seen.has(step.id)) return [];
    seen.add(step.id);
    const lines: string[] = [];
    const linked = linkedLanes(step.id, ids, elements, rule);
    if (linked.length) {
      const act = activity?.get(step.id);
      n += 1;
      const label = clean(`${n}. ${step.id} ${step.title}${act ? ` x${act.count} last ${act.last}` : ""}`);
      if (linked.length >= 2) {
        lines.push(`${pad}${alias(linked[0])}->>${alias(linked[1])}: ${label}`);
      } else {
        lines.push(`${pad}Note over ${alias(linked[0])}: ${label}`);
      }
    }
    const branches = stepBranches(step, inSet);
    if (branches.length < 2) {
      for (const b of branches) lines.push(...walk(byId.get(b.target)!, pad));
      return lines;
    }
    if (!fragments) {
      const list = branches.map((b) => (b.label ? `${b.label} → ${b.target}` : b.target)).join(", ");
      if (ids.length) lines.push(`${pad}Note over ${alias(ids[0])}: ${clean(`${step.id} branches to ${list}`)}`);
      for (const b of branches) lines.push(...walk(byId.get(b.target)!, pad));
      return lines;
    }
    // Unlabelled branches sort first, so every `opt` closes before the `alt` opens.
    let alt = false;
    for (const b of branches) {
      const body = walk(byId.get(b.target)!, `${pad}  `);
      if (!body.length) continue;
      if (b.label) {
        lines.push(`${pad}${alt ? "else" : "alt"} ${clean(b.label)}`, ...body);
        alt = true;
      } else {
        lines.push(`${pad}opt`, ...body, `${pad}end`);
      }
    }
    if (alt) lines.push(`${pad}end`);
    return lines;
  };
  for (const step of steps) out.push(...walk(step, "  "));
  return out.join("\n");
}
