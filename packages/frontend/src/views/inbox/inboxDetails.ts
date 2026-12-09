/**
 * @implements WID-047
 * @implements REQ-062
 *
 * Shared shape for the Inbox details panel: one selected row's full
 * information, as opposed to the summarized fields shown in the list row
 * itself. `source` links into the run/agent/delivery-element section the
 * item came from (same `href`/`onOpen` contract as the Timeline details
 * panel — `onOpen` takes over the click for in-app routing, `href` alone
 * lets it degrade to a plain link). `history` lists prior attempts/answers
 * oldest-first; `actions` are the same row actions the list itself exposes
 * (both rendered via the shared `InboxRowActions`), handed in by the caller
 * rather than built here.
 */

import type { ReactNode } from "react";

export interface InboxSourceLink {
  label: string;
  href?: string;
  onOpen?: () => void;
}

export interface InboxHistoryEntry {
  id: string;
  when?: string;
  actor?: string;
  summary: string;
}

export interface InboxAction {
  id: string;
  label: string;
  onSelect: () => void;
  disabled?: boolean;
  /** Raw answer token shown as the chip's tooltip (CON-064). */
  tip?: string;
  /** Destructive answer: drawn secondary (CON-065). */
  secondary?: boolean;
}

/** The GateDecision journal record of a gate item (ENT-013), as the card shows it. */
export interface InboxGateDecision {
  verdict: string;
  /** `auto` | `consensus:<scope>` | `human:<id>`. */
  by: string;
  rationale?: string;
  /** Reason code of a non-ruling decision, e.g. `self_review_forbidden`. */
  reason?: string;
  evidenceRefs?: string[];
}

/** @implements COM-819 — a refused-analysis question as data, not one text string. */
export interface InboxRefusal {
  title: string;
  findings: Array<{ kind: "coverage" | "fidelity" | "invented"; quote: string; note: string }>;
  /** Element id of the analysis document under review. */
  analysisRef?: string;
  /** One line per answer option (accept / retry / not_a_bug). */
  options: Array<{ id: string; description: string }>;
  /** Full validator verdict and analysis, shown only behind Show raw. */
  raw?: unknown;
}

export interface InboxItemDetails {
  id: string;
  /** The item's kind — e.g. "Question", "Gate", "Blocked", "Failed". */
  kind: string;
  status: string;
  source?: InboxSourceLink;
  /** Element the item is about, selecting it on click (CON-083, WID-047). */
  element?: InboxSourceLink;
  /** Plan the item belongs to, for a delivery question. */
  planId?: string;
  /** Ids of the acceptance criteria that failed, for a delivery question. */
  failedCriteria?: string[];
  /** Full question text, or blocking/failure reason — never truncated here. */
  text: string;
  /** Answer choices offered alongside the question (REQ-062), if any. */
  options?: string[];
  /** Rule that raised the question and the autonomy boundary it hit (REQ-062). */
  rule?: string;
  boundary?: string;
  /** Last GateDecision for a gate item (ENT-013). */
  decision?: InboxGateDecision;
  refusal?: InboxRefusal;
  history?: InboxHistoryEntry[];
  actions?: InboxAction[];
  /** Extra input and any failure message follow the actions into the open panel. */
  actionForm?: ReactNode;
  actionError?: string;
}
