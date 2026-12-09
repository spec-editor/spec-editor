"use client";

/**
 * @implements COM-177
 *
 * The one frontend module that acts on an item waiting for the owner's
 * decision. It exports exactly one handler per action — Approve, Reject,
 * Answer, Retry, Refine — and every handler makes exactly one client call
 * (`McpClient.callToolJson`), so both entry points that offer these
 * actions (the Owner Inbox rows, WID-045, and the delivery inspector) run
 * the same code and the same call instead of each having its own.
 *
 * The allowed action set is derived from the kind the shared selector
 * (COM-176, `shell/ownerInboxSelector.ts`) assigned to the item — gate →
 * Approve/Reject, question → Answer, failed → Retry, blocked → Refine —
 * this module classifies nothing itself.
 *
 * One client call per action, resolved through `actionCalls`: answering a
 * question is an OSS-core tool, so Answer/Retry/Refine (a Retry/Refine is
 * the owner answering the escalation question that blocked/failed work
 * raised) are wired here. A gate decision is not part of the open-source
 * core, so Approve/Reject have no call until a bundle registers one via
 * `registerOwnerInboxActionCall` — the same cross-boundary extension-point
 * pattern `registerOwnerInboxSource` uses for the items themselves. Until
 * then the handler rejects with a readable error rather than silently
 * doing nothing.
 *
 * No state store of its own: a handler returns the call's result (or
 * throws) to the caller, which refreshes its own view — for the Inbox that
 * is `useOwnerInboxItems().refresh`.
 */
import type { McpClient } from "@/mcp/McpClient";
import type { OwnerInboxKind } from "./ownerInboxSelector";

export type OwnerInboxActionId = "approve" | "reject" | "answer" | "retry" | "refine";

/** Which actions an item of each kind offers — WID-045's table, kept once. */
const ALLOWED_ACTIONS_BY_KIND: Record<OwnerInboxKind, readonly OwnerInboxActionId[]> = {
  gate: ["approve", "reject"],
  question: ["answer"],
  failed: ["retry"],
  blocked: ["refine"],
  answered_closed: [],
};

export const OWNER_INBOX_ACTION_LABELS: Record<OwnerInboxActionId, string> = {
  approve: "Approve",
  reject: "Reject",
  answer: "Answer",
  retry: "Retry",
  refine: "Refine",
};

/** The actions this item's kind allows, in a stable order. */
export function allowedOwnerInboxActions(kind: OwnerInboxKind): readonly OwnerInboxActionId[] {
  return ALLOWED_ACTIONS_BY_KIND[kind] ?? [];
}

/** What a handler acts on: the item's id, the kind COM-176 gave it, and
 * whatever extra call arguments the item's source attached (e.g. which
 * gate the row is about, or which escalation question a blocked/failed
 * item is waiting on). */
export interface OwnerInboxActionTarget {
  id: string;
  kind: OwnerInboxKind;
  payload?: Record<string, unknown>;
}

export interface OwnerInboxActionCall {
  /** Tool name — one call per action, never a sequence. */
  tool: string;
  args: (target: OwnerInboxActionTarget, text: string) => Record<string, unknown>;
}

const ANSWER_TOOL = "answer_question";

/** The escalation question a blocked/failed item is waiting on, falling
 * back to the item's own id (a question item is its own target). */
function questionIdOf(target: OwnerInboxActionTarget): string {
  const fromPayload = target.payload?.question_id;
  return typeof fromPayload === "string" && fromPayload ? fromPayload : target.id;
}

const actionCalls: Record<OwnerInboxActionId, OwnerInboxActionCall | null> = {
  answer: { tool: ANSWER_TOOL, args: (target, text) => ({ question_id: questionIdOf(target), answer: text }) },
  retry: { tool: ANSWER_TOOL, args: (target) => ({ question_id: questionIdOf(target), answer: "retry" }) },
  refine: { tool: ANSWER_TOOL, args: (target) => ({ question_id: questionIdOf(target), answer: "refine" }) },
  approve: null,
  reject: null,
};

/** Extension point for a bundle that owns an action's backend tool (gate
 * decisions) to wire it into these same five handlers. */
export function registerOwnerInboxActionCall(action: OwnerInboxActionId, call: OwnerInboxActionCall): void {
  actionCalls[action] = call;
}

/** False for an action whose client call no installed bundle provides —
 * the caller renders it disabled instead of offering a dead button. */
export function isOwnerInboxActionAvailable(action: OwnerInboxActionId): boolean {
  return actionCalls[action] !== null;
}

function callOwnerInboxAction(
  action: OwnerInboxActionId,
  mcp: McpClient,
  target: OwnerInboxActionTarget,
  text: string,
): Promise<unknown> {
  const call = actionCalls[action];
  if (!call) {
    return Promise.reject(new Error(`No client call is available for "${OWNER_INBOX_ACTION_LABELS[action]}"`));
  }
  return mcp.callToolJson(call.tool, call.args(target, text));
}

export function approveOwnerInboxItem(mcp: McpClient, target: OwnerInboxActionTarget): Promise<unknown> {
  return callOwnerInboxAction("approve", mcp, target, "");
}

export function rejectOwnerInboxItem(mcp: McpClient, target: OwnerInboxActionTarget): Promise<unknown> {
  return callOwnerInboxAction("reject", mcp, target, "");
}

export function answerOwnerInboxItem(
  mcp: McpClient,
  target: OwnerInboxActionTarget,
  answer: string,
): Promise<unknown> {
  return callOwnerInboxAction("answer", mcp, target, answer);
}

export function retryOwnerInboxItem(mcp: McpClient, target: OwnerInboxActionTarget): Promise<unknown> {
  return callOwnerInboxAction("retry", mcp, target, "");
}

export function refineOwnerInboxItem(mcp: McpClient, target: OwnerInboxActionTarget): Promise<unknown> {
  return callOwnerInboxAction("refine", mcp, target, "");
}

/** The same five handlers by action id, for a caller that renders the
 * allowed set generically (the Inbox row). */
export const OWNER_INBOX_ACTION_HANDLERS: Record<
  OwnerInboxActionId,
  (mcp: McpClient, target: OwnerInboxActionTarget, text: string) => Promise<unknown>
> = {
  approve: (mcp, target) => approveOwnerInboxItem(mcp, target),
  reject: (mcp, target) => rejectOwnerInboxItem(mcp, target),
  answer: (mcp, target, text) => answerOwnerInboxItem(mcp, target, text),
  retry: (mcp, target) => retryOwnerInboxItem(mcp, target),
  refine: (mcp, target) => refineOwnerInboxItem(mcp, target),
};
