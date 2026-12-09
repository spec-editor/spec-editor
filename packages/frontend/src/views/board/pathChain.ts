/**
 * views/board/pathChain.ts — the critical-path chain of a feature for the
 * Path tab: open prerequisites, then Analysis, Plan, Coding, Verify,
 * Release, Done, each with its state. No time-to-done estimate is derived.
 *
 * @implements CON-175 — the chain from now to Done.
 * @implements CON-176 — the BLOCKS step, its reason and the blocker count.
 * @implements CON-177 — step states only, no estimate.
 */
import { STAGES, type FeatureRow, type Stage } from "./featureRows";

export type StepState = "done" | "running" | "waiting" | "not_started";
export type BlockReason = "declared dependency" | "sibling plan" | "coder canary" | "provider pause" | "open question";

export interface PathStep {
  key: string;
  label: string;
  state: StepState;
  /** ISO time of the last event of the step, when known. */
  time: string | null;
  /** COM-2340: time of the step as the server returned it (null = no data). */
  timeS: number | null;
  /** Card or element the step links to. */
  link: string;
  blocks: BlockReason | null;
}

export interface PathChain {
  steps: PathStep[];
  blockers: number;
}

const STEP_LABEL: Record<Stage, string> = {
  Analysis: "Analysis", Planned: "Plan", Coding: "Coding", Testing: "Verify", Tested: "Tested", Release: "Release", Done: "Done",
};

/** The feature whose source or element is `id`. */
export function featureOf(rows: FeatureRow[], id: string): FeatureRow | undefined {
  return rows.find((r) => r.id === id) ?? rows.find((r) => r.elements.some((e) => e.id === id));
}

export function pathChain(feature: FeatureRow, all: FeatureRow[]): PathChain {
  const open = feature.elements.filter((e) => !e.confirmed && !e.tested);
  const held = open.find((e) => e.whereState === "held" || e.whereState === "question" || e.whereReason || e.blockedBy.length > 0);
  const own = new Set(feature.elements.map((e) => e.id));
  const ids = [...new Set(open.flatMap((e) => e.blockedBy))];
  const reasonOf = (e: NonNullable<typeof held>): BlockReason | null => {
    if (e.whereState === "question") return "open question";
    if (e.whereState === "held") return "provider pause";
    if (/canary/i.test(e.whereReason ?? "")) return "coder canary";
    if (e.blockedBy.some((b) => own.has(b) || /^PLN|^PLAN/i.test(b))) return "sibling plan";
    return e.blockedBy.length > 0 ? "declared dependency" : null;
  };
  const stepsFor = (stage: Stage, current: number): PathStep => {
    const i = STAGES.indexOf(stage);
    const here = feature.elements.filter((e) => e.stage === stage);
    const state: StepState = feature.done || i < current ? "done" : i > current ? "not_started" : held && held.stage === stage ? "waiting" : "running";
    const el = here[0];
    const reason = i === current && held && held.stage === stage ? reasonOf(held) : null;
    return { key: stage, label: STEP_LABEL[stage], state, time: here.map((e) => e.lastEvent).filter(Boolean).sort().pop() ?? null, timeS: el?.usage?.time_s ?? null, link: el?.id ?? feature.id, blocks: reason };
  };
  const current = STAGES.indexOf(feature.stage);
  const prereqs: PathStep[] = ids.map((id) => {
    const other = all.flatMap((r) => r.elements.map((e) => ({ r, e }))).find(({ e }) => e.id === id);
    const e = other?.e;
    return {
      key: `pre-${id}`,
      label: `${id}${e ? ` — ${STEP_LABEL[e.stage]}` : ""}`,
      state: !e || e.confirmed ? "done" : e.whereState === "running" ? "running" : "waiting",
      time: e?.lastEvent ?? null,
      timeS: e?.usage?.time_s ?? null,
      link: id,
      blocks: null,
    } satisfies PathStep;
  });
  const steps = [...prereqs, ...STAGES.map((s) => stepsFor(s, current))];
  return { steps, blockers: prereqs.filter((p) => p.state !== "done").length };
}
