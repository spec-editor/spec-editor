/**
 * @implements WID-041
 *
 * Shared shape for a Timeline element's detail fields, rendered by both the
 * hover card (TimelineDetailsCard.tsx) and the pinned panel
 * (TimelineDetailsPanel.tsx) so the two stay in sync. Fields are all
 * optional except `id`/`what`: a marker only carries the ones that apply to
 * it (e.g. a breakpoint has no `cost`), and `renderDetailFields` below skips
 * whatever is absent rather than rendering an empty row.
 */

import { uiText } from "../../config/uiPresentation";

export interface TimelineDetailLink {
  label: string;
  href?: string;
  /** Opens the referenced object in the Deliver inspector; when set, takes
   * over the click instead of navigating `href`. */
  onOpen?: () => void;
}

export interface TimelineElementDetails {
  id: string;
  /** The element itself — e.g. "deploy-2026-09-24T18:02" or a delivery name. */
  what: string;
  /** The element's type — e.g. "deployment", "incident", "breakpoint". */
  kind?: string;
  /** Who acted — agent/role/environment. */
  who?: string;
  /** Spec element the run worked on — shown for run capsules. */
  elementId?: string;
  duration?: string;
  outcome?: string;
  /** Why the run ended with that outcome (e.g. `run/aborted` reason, WID-037). */
  reason?: string;
  cost?: string;
  /** The model a run called — shown for run capsules. */
  model?: string;
  links?: TimelineDetailLink[];
}

export interface TimelineDetailField {
  label: string;
  value: string;
}

/** Only the fields present on `details` are returned, in a fixed display
 * order — the card/panel never show a blank "Cost:" row for an element that
 * has none. */
export function renderDetailFields(
  details: TimelineElementDetails,
  formatModel: (model: string) => string = (m) => m,
): TimelineDetailField[] {
  const fields: TimelineDetailField[] = [];
  if (details.kind) fields.push({ label: uiText("timelineDetailType"), value: details.kind });
  if (details.elementId) fields.push({ label: uiText("timelineDetailElementId"), value: details.elementId });
  if (details.who) {
    fields.push({ label: uiText(details.kind === "run" ? "timelineDetailRole" : "timelineDetailWho"), value: details.who });
  }
  if (details.duration) fields.push({ label: uiText("timelineDetailDuration"), value: details.duration });
  if (details.outcome) {
    const value =
      details.reason && !details.outcome.includes(details.reason)
        ? `${details.outcome} (${details.reason})`
        : details.outcome;
    fields.push({ label: uiText("timelineDetailOutcome"), value });
  }
  if (details.cost) fields.push({ label: uiText("timelineDetailCost"), value: details.cost });
  if (details.model) fields.push({ label: uiText("timelineDetailModel"), value: formatModel(details.model) });
  return fields;
}
