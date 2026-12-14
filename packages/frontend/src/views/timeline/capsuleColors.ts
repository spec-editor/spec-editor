/**
 * @implements WID-037
 * @implements WID-038
 *
 * Color mapping for the Timeline's duration capsules: an incident's color
 * follows its phase, an agent run's color follows its outcome. A deploy has no
 * phase/outcome to color by — one deploy is told from the next by its
 * version/build-hash caption — so its capsule carries only the one distinction
 * the caption cannot make: a record whose build the journal never confirmed
 * (no hash to caption with at all, WID-036) is drawn in the warning color of
 * the legend's "Deploy without a confirmed build" entry instead of the plain
 * deploy color.
 *
 * Colors are drawn from the app's existing status palette
 * (`--success`/`--warning`/`--error`/`--run-aborted`/`--run-lost`/`--accent`/`--text-muted` in
 * globals.css) so capsules read consistently with every other status
 * indicator in the UI instead of inventing a second color language just for
 * the Timeline.
 */

export const DEPLOY_CAPSULE_COLOR = "var(--accent)";

/** A deploy with no confirmed build (`isDeployBuildUnconfirmed`, deploySpan.ts):
 * the record is real, its build is not, hence warning rather than the plain
 * deploy color. */
export const DEPLOY_UNCONFIRMED_CAPSULE_COLOR = "var(--warning)";

export const RUN_ABORTED_CAPSULE_COLOR = "var(--run-aborted)";
export const RUN_LOST_CAPSULE_COLOR = "var(--run-lost)";

export function deployCapsuleColor(buildUnconfirmed: boolean): string {
  return buildUnconfirmed ? DEPLOY_UNCONFIRMED_CAPSULE_COLOR : DEPLOY_CAPSULE_COLOR;
}

/**
 * The phase an incident is colored by is the phase its source has in the
 * delivery (`SourcePhase`, src/delivery/analysis_retry.py) — plus the two
 * element-lifecycle statuses a source can carry that the delivery phases do
 * not name (`draft`, `deprecated`; src/storage/models.py `ElementStatus`).
 * There is exactly this one vocabulary: an incident reported against a
 * delivery source never carries a phase name invented for the Timeline, so a
 * value like `in_progress` or `released` is colored by what it means instead
 * of falling through to the "unknown" color.
 *
 * Three buckets, matching the three incident entries of the legend:
 *  - error   — reported, no fix under way yet (including `blocked`: stuck is
 *              not progress);
 *  - warning — a fix is under way or done but not out (`tested` is
 *              "acceptance criteria passed", not "over");
 *  - success — seen working live (`confirmed`) or out of the delivery:
 *              released, closed, or dropped.
 */
const INCIDENT_PHASE_COLORS: Record<string, string> = {
  incoming: "var(--error)",
  draft: "var(--error)",
  analysis: "var(--error)",
  clarify: "var(--error)",
  reviewed: "var(--error)",
  planned: "var(--error)",
  blocked: "var(--error)",
  in_progress: "var(--warning)",
  testing: "var(--warning)",
  tested: "var(--warning)",
  confirmed: "var(--success)",
  released: "var(--success)",
  closed: "var(--success)",
  deprecated: "var(--success)",
};

/** An unrecognized phase falls back to the "still open" color rather than a
 * neutral gray: an incident is a bad-state indicator until it's known to be
 * released/closed. */
const INCIDENT_PHASE_FALLBACK = "var(--error)";

export function incidentPhaseColor(phase: string): string {
  return INCIDENT_PHASE_COLORS[phase.toLowerCase()] ?? INCIDENT_PHASE_FALLBACK;
}

/** `stopped_*` (stopped_stall, stopped_repeat, ...) is an open-ended family,
 * not a fixed enum, so it's matched by prefix rather than listed by value —
 * see src/agents/evidence/collector.py's `_STOPPED_RE`.
 * @implements WID-037 */
export function agentRunOutcomeColor(outcome: string): string {
  const normalized = outcome.toLowerCase();
  if (normalized === "success") return "var(--success)";
  if (normalized === "failed" || normalized === "error_max_turns") return "var(--error)";
  if (normalized === "aborted") return RUN_ABORTED_CAPSULE_COLOR;
  if (normalized === "lost") return RUN_LOST_CAPSULE_COLOR;
  if (normalized.startsWith("stopped_")) return "var(--warning)";
  return "var(--text-muted)";
}

/**
 * @implements WID-037
 * @implements REQ-056 — the Timeline's legend explains colours in the same
 * buckets the capsules are coloured by, so the legend key and the colour are
 * decided in one place: an open-ended phase/outcome family maps onto exactly
 * one legend entry of `config/ui-presentation.json`'s `timeline` legend.
 */
export const DEPLOY_LEGEND_KEY = "deploy";
export const DEPLOY_UNCONFIRMED_LEGEND_KEY = "deploy:unconfirmed";
export const RUN_ABORTED_LEGEND_KEY = "run:aborted";
export const RUN_LOST_LEGEND_KEY = "run:lost";

/** Same one decision as `incidentLegendKey` makes for a phase: the legend
 * entry follows the colour the deploy capsule is actually painted with, so the
 * legend never claims an unconfirmed-build notation the environment lanes
 * don't draw (REQ-056). */
export function deployLegendKey(buildUnconfirmed: boolean): string {
  return deployCapsuleColor(buildUnconfirmed) === DEPLOY_UNCONFIRMED_CAPSULE_COLOR
    ? DEPLOY_UNCONFIRMED_LEGEND_KEY
    : DEPLOY_LEGEND_KEY;
}

export function incidentLegendKey(phase: string): string {
  // One decision, one place: the legend bucket follows the colour the capsule
  // is actually painted with, so a phase and its legend entry can never drift
  // apart (`tested` is warning in both, `confirmed`/`released`/`closed`
  // success in both).
  const color = incidentPhaseColor(phase);
  if (color === "var(--success)") return "incident:resolved";
  if (color === "var(--warning)") return "incident:mitigating";
  return "incident:open";
}

// @implements WID-037
export function agentRunLegendKey(outcome: string): string {
  const normalized = outcome.toLowerCase();
  if (normalized === "success") return "run:success";
  if (normalized === "failed" || normalized === "error_max_turns") return "run:failed";
  if (normalized === "aborted") return RUN_ABORTED_LEGEND_KEY;
  if (normalized === "lost") return RUN_LOST_LEGEND_KEY;
  if (normalized.startsWith("stopped_")) return "run:stopped";
  return "run:unknown";
}
