"use client";

/**
 * @implements COM-176
 * @implements REQ-062
 * @implements WID-082
 * @implements COM-1011
 * @implements COM-1012
 * @implements COM-3097
 * @implements CON-045 — carry the question's element source into Discuss
 *
 * The one frontend selector that gathers items waiting on the owner's
 * decision and classifies them. OSS itself only has one real source today
 * — open questions, via the server's prepared `inbox` feed — since gates, blocked work and
 * failed tasks live in Pipeline/Agents/Runs/Delivery, which are plugin
 * territory (see the core/plugin boundary: this module must not name or import
 * that data). A plugin bundle contributes its own items through
 * `registerOwnerInboxSource`, the same cross-boundary extension-point
 * pattern `shell/registry.ts` uses for header actions and view tools,
 * instead of standing up a second selector.
 *
 * Every item gets exactly one kind: question, gate, blocked, failed or
 * answered_closed. `ACTIVE_OWNER_INBOX_KINDS` (question/gate/blocked/
 * failed) is what "active" means for both derived results this selector
 * hands out — the ordered item list (Owner Inbox, WID-044) and the active
 * count (the App bar badge, WID-048). Consumers read one or the other off
 * the same `useOwnerInboxItems()` call; neither keeps its own fetch or
 * classification, so the two can never disagree.
 *
 * Per COM-176's own model text, the selector keeps no state store of its
 * own: `useOwnerInboxItems` is a plain hook, and each mounted consumer
 * polls independently through its own effect/timer. `refresh()` does not
 * cache anything either — it only tells every mounted consumer to re-read
 * its sources now, so an action taken in the Owner Inbox list updates that
 * list AND the App bar counter in the same pass instead of each waiting
 * out its own poll interval (WID-044's auto-removal, WID-048's live
 * value).
 */
import { useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import type { McpClient } from "@/mcp/McpClient";
import { useSseEvents } from "@/mcp/useSseEvents";
import type { InboxHistoryEntry, InboxRefusal } from "@/views/inbox/inboxDetails";
import type { InboxFilterKind, InboxSourceKind } from "@/views/inbox/inboxFilters";
import { DEFAULT_OBSERVATION_WINDOW, viewStateFromUrl } from "@/views/element/elementViewUrl";

export type OwnerInboxKind = "question" | "gate" | "blocked" | "failed" | "answered_closed";

/** Kinds that count as "waiting on the owner" — everything except a item
 * that has already been answered/closed. */
export const ACTIVE_OWNER_INBOX_KINDS: readonly OwnerInboxKind[] = ["question", "gate", "blocked", "failed"];

/** @implements WID-044 — the one "is this row still waiting" rule; the
 * list's active part and the App bar count (WID-048) both read it. */
export function isActiveOwnerInboxKind(kind: OwnerInboxKind): boolean {
  return ACTIVE_OWNER_INBOX_KINDS.includes(kind);
}

/** @implements WID-044 — the visible kind label every row carries. */
export const OWNER_INBOX_KIND_LABELS: Record<OwnerInboxKind, string> = {
  question: "Question",
  gate: "Gate",
  blocked: "Blocked",
  failed: "Failed",
  answered_closed: "Answered/closed",
};

/** The WID-046 filter-bar key of each kind. */
export const OWNER_INBOX_FILTER_KIND: Record<OwnerInboxKind, InboxFilterKind> = {
  question: "question",
  gate: "gate",
  blocked: "blocked",
  failed: "failed",
  answered_closed: "answered-closed",
};

/** Proposal of the operator-on-duty role: answer, class, answerer actor and evidence (COM-1569). */
export interface InboxProposal {
  answer: string;
  class: string;
  actor?: string;
  confidence?: number;
  evidence?: Array<Record<string, unknown>>;
}

export interface OwnerInboxSourceItem {
  proposal?: InboxProposal;
  id: string;
  kind: OwnerInboxKind;
  title: string;
  text: string;
  /** Model element the question is about, from its stored source. */
  elementId?: string;
  /** Element ids the question context names (COM-2575). */
  elementIds?: string[];
  status: string;
  timestamp?: string;
  sourceLabel?: string;
  sourceKind?: InboxSourceKind;
  /** CON-148: money spent so far on the related source or element, in USD; omitted when unknown. */
  costUsd?: number;
  /** CON-148: the related element's feature or module, else the source title; omitted when unknown. */
  feature?: string;
  /** Answer choices offered with the question, if any (REQ-062). */
  options?: string[];
  /** Besides `options`, the owner may type a free-text answer (CON-066). */
  freeTextAllowed?: boolean;
  /** Structured refused-analysis question (COM-819), if the source wrote one. */
  refusal?: InboxRefusal;
  /** Earlier attempts/answers, shown in the WID-047 details panel. */
  history?: InboxHistoryEntry[];
  /** `text` is only the first line; the full question comes from
   * `loadOwnerInboxQuestion` when the row is opened. */
  truncated?: boolean;
  /** SRC-BUG-801: handled by an agent (server-marked). */
  handled?: boolean;
  /** Whom the question is addressed to; a gate defaults to `team`. */
  audience?: "owner" | "team";
  /** Rule that raised the question and the autonomy boundary (REQ-062). */
  rule?: string;
  boundary?: string;
  /** Extra call arguments the shared actions module (COM-177) needs for
   * this item — e.g. which gate a gate item is about, or the escalation
   * question a blocked/failed item is waiting on. */
  actionPayload?: Record<string, unknown>;
  /** The item's own element is obsolete (e.g. an obsolete breakpoint). */
  obsolete?: boolean;
  /** Status of the element the item is about; confirmed/deprecated ones are never waiting. */
  elementStatus?: string;
  /** Failed items only: the plan is no longer the element's current plan (superseded or closed). */
  planNotCurrent?: boolean;
  /** Failed items only: the failed task has a later successful attempt. */
  laterSuccess?: boolean;
  /** Failed items only: statuses of the plan's elements. */
  planElementStatuses?: string[];
}

export interface ClassifiedOwnerInboxItem extends OwnerInboxSourceItem {
  active: boolean;
}

/** @implements COM-1011 — whom an item is addressed to: the source's own
 * `audience`; without one a gate is `team`, anything else `owner`. */
export function inboxItemAudience(item: Pick<OwnerInboxSourceItem, "audience" | "kind">): "owner" | "team" {
  return item.audience ?? (item.kind === "gate" ? "team" : "owner");
}

/** @implements WID-046 — a question whose text starts with [team:…] counts as team whatever audience was stored. */
function isTeamItem(item: OwnerInboxSourceItem): boolean {
  const teamTagged = item.kind === "question" && /^\s*\[team:/i.test(item.text);
  return (inboxItemAudience(item) === "team" || teamTagged) && (item.kind === "question" || item.kind === "gate");
}

/** An owner product-decision question or an untriaged breakpoint; failed,
 * blocked and release-hold items belong to the Ops screen, not the inbox. */
function asksOwnerDecision(item: OwnerInboxSourceItem): boolean {
  return item.kind === "question" || item.kind === "gate" || item.sourceLabel === "breakpoint";
}

/** @implements WID-044 — rows the Owner Inbox lists: owner decisions to take
 * and rows already answered/closed; a team-audience question is never listed,
 * failed, blocked and release-hold items are listed on the Ops screen. */
export function isListedInOwnerInbox(item: OwnerInboxSourceItem): boolean {
  if (isTeamItem(item)) return false;
  return item.kind === "answered_closed" || asksOwnerDecision(item);
}

const SETTLED_ELEMENT_STATUSES = ["confirmed", "deprecated"];

/** COM-176.classify — exactly one kind and one active flag per item. A
 * captured, untriaged breakpoint arrives from its source with an active kind.
 * Obsolete items and items of confirmed/deprecated elements are settled. */
export function classifyOwnerInboxItems(items: readonly OwnerInboxSourceItem[]): ClassifiedOwnerInboxItem[] {
  return items.map((item) => {
    const planDead =
      (item.kind === "failed" || item.kind === "blocked") &&
      (item.planNotCurrent === true ||
        (item.kind === "failed" && item.laterSuccess === true) ||
        (item.planElementStatuses ?? []).some((s) => SETTLED_ELEMENT_STATUSES.includes(s)));
    const settled =
      item.obsolete === true || planDead || SETTLED_ELEMENT_STATUSES.includes(item.elementStatus ?? "");
    const kind: OwnerInboxKind = settled ? "answered_closed" : item.kind;
    return { ...item, kind, active: isActiveOwnerInboxKind(kind) && asksOwnerDecision(item) && !isTeamItem(item) && item.handled !== true };
  });
}

/** COM-176.count — activeCount and the ordered items from one classify result. */
export function countOwnerInboxItems(items: readonly OwnerInboxSourceItem[]): {
  items: ClassifiedOwnerInboxItem[];
  activeCount: number;
  teamCount: number;
} {
  const classified = classifyOwnerInboxItems(items);
  return {
    items: classified,
    activeCount: classified.filter((item) => item.active).length,
    teamCount: classified.filter((item) => item.kind !== "answered_closed" && isTeamItem(item)).length,
  };
}

type OwnerInboxSource = (mcp: McpClient) => Promise<OwnerInboxSourceItem[]>;

const proSources: OwnerInboxSource[] = [];

/** Extension point for a plugin to contribute gate/blocked/failed
 * items into this one shared selector — never a second selector of its
 * own. A source that throws or rejects is dropped from that poll rather
 * than breaking the other sources. */
export function registerOwnerInboxSource(source: OwnerInboxSource): void {
  proSources.push(source);
}

interface QuestionRow {
  id: string;
  agent?: string;
  source?: string;
  /** Element ids the question context names (COM-2575). */
  element_ids?: string[];
  question?: string;
  /** Feed rows only: the question's own one-line title, if it has one. */
  title?: string;
  /** Feed rows only: `question` is the first line of a longer text. */
  truncated?: boolean;
  options?: string[];
  free_text_allowed?: boolean;
  refused_analysis?: InboxRefusal;
  status?: string;
  timestamp?: string;
  audience?: "owner" | "team";
  /** SRC-BUG-801: an agent handles it; not counted by the server. */
  handled?: boolean;
  rule?: string;
  boundary?: string;
  /** Operator-on-duty proposal (COM-1569) stored on the question. */
  proposal?: InboxProposal;
  /** CON-148: spend so far on the question's source or element, if the server knows it. */
  cost_usd?: number | null;
  /** CON-148: feature/module of the question's element, or its source title. */
  feature?: string;
}

/** @implements COM-3097 — lifecycle states of a raw Incoming signal before analysis (E2). */
export type IncomingSignalState =
  | "new"
  | "in_analysis"
  | "turned_into_changes"
  | "merged"
  | "declined";

export interface IncomingSignalAttachment {
  name: string;
  url?: string;
  contentType?: string;
}

/** @implements COM-3097 — one raw signal from the queue of sources before analysis,
 * projected from the single `inbox` feed response (one-door rule, E1/E2/E5). */
export interface IncomingSignalItem {
  id: string;
  channel: string;
  sender: string;
  time?: string;
  shortText: string;
  attachments: IncomingSignalAttachment[];
  state: IncomingSignalState;
  changedElements?: string[];
  mergedInto?: string;
  declineReason?: string;
  relatedSources?: string[];
  looksLike?: string;
  active: boolean;
}

export interface OwnerInboxStream<T> {
  items: T[];
  count: number | undefined;
}

/** @implements COM-3097 — Decisions and Incoming streams with their own counters. */
export interface OwnerInboxStreams {
  decisions: OwnerInboxStream<ClassifiedOwnerInboxItem>;
  incoming: OwnerInboxStream<IncomingSignalItem>;
}

/** @implements COM-3097 — COM-3097.select_inbox_streams: project Decisions and Incoming streams
 * with their own counters from the single shared inbox snapshot (one-door rule: no second queue). */
export function selectInboxStreams(input: {
  decisionsItems: readonly ClassifiedOwnerInboxItem[];
  decisionsCount: number | undefined;
  incomingItems: readonly IncomingSignalItem[];
  incomingCount: number | undefined;
  loaded: boolean;
}): OwnerInboxStreams {
  const decisions = input.decisionsItems.filter(isListedInOwnerInbox);
  const incoming = [...input.incomingItems];
  return {
    decisions: {
      items: decisions,
      count: input.loaded ? input.decisionsCount : undefined,
    },
    incoming: {
      items: incoming,
      count: input.loaded
        ? (input.incomingCount ?? incoming.filter((item) => item.active).length)
        : undefined,
    },
  };
}

interface IncomingSignalRow {
  id: string;
  channel?: string;
  sender?: string;
  time?: string;
  short_text?: string;
  attachments?: Array<string | { name?: string; url?: string; content_type?: string }>;
  state?: IncomingSignalState;
  changed_elements?: string[];
  merged_into?: string;
  decline_reason?: string;
  related_sources?: string[];
  looks_like?: string;
}

/** The server's prepared owner feed (`inbox` with `answered_since`). */
interface InboxFeedResult {
  open_count?: number;
  open_count_owner?: number;
  open_count_team?: number;
  questions?: QuestionRow[];
  incoming?: IncomingSignalRow[];
  incoming_count?: number;
}

const WINDOW_RE = /^(\d+)([hdw])$/;
const WINDOW_UNIT_MS: Record<string, number> = { h: 3_600_000, d: 86_400_000, w: 604_800_000 };

/** The page's observation window (`?window=24h|7d|4w`, `views/element/
 * elementViewUrl.ts`) as milliseconds; an unrecognized value reads as the
 * default, like the server's own `_resolve_window`. */
export function observationWindowMs(value: string): number {
  const m = WINDOW_RE.exec(value) ?? WINDOW_RE.exec(DEFAULT_OBSERVATION_WINDOW)!;
  return Number(m[1]) * WINDOW_UNIT_MS[m[2]];
}

function answeredSince(): string {
  const win = typeof window === "undefined" ? DEFAULT_OBSERVATION_WINDOW : viewStateFromUrl(window).window;
  return new Date(Date.now() - observationWindowMs(win)).toISOString();
}

function toQuestionItem(q: QuestionRow): OwnerInboxSourceItem {
  const status = q.status ?? "open";
  return {
    id: q.id,
    kind: status === "open" ? ("question" as const) : ("answered_closed" as const),
    title: q.title ?? q.refused_analysis?.title ?? (q.question ?? q.id).split("\n")[0],
    refusal: q.refused_analysis,
    text: q.question ?? "",
    elementId: q.source,
    elementIds: q.element_ids,
    truncated: q.truncated === true,
    options: q.options,
    freeTextAllowed: q.free_text_allowed === true,
    status,
    audience: q.audience,
    handled: q.handled === true,
    rule: q.rule,
    boundary: q.boundary,
    proposal: q.proposal,
    timestamp: q.timestamp,
    sourceLabel: q.agent,
    sourceKind: "agent" as const,
    costUsd: typeof q.cost_usd === "number" ? q.cost_usd : undefined,
    feature: q.feature || undefined,
  };
}

function toIncomingSignalItem(row: IncomingSignalRow): IncomingSignalItem {
  const state: IncomingSignalState = row.state ?? "new";
  const attachments: IncomingSignalAttachment[] = (row.attachments ?? []).map((att) =>
    typeof att === "string"
      ? { name: att }
      : { name: att.name ?? att.url ?? "", url: att.url, contentType: att.content_type },
  );
  return {
    id: row.id,
    channel: row.channel ?? "",
    sender: row.sender ?? "",
    time: row.time,
    shortText: row.short_text ?? "",
    attachments,
    state,
    changedElements: row.changed_elements,
    mergedInto: row.merged_into,
    declineReason: row.decline_reason,
    relatedSources: row.related_sources,
    looksLike: row.looks_like,
    active: state === "new",
  };
}

/** The question and incoming parts of the feed in ONE small answer: the server counts the
 * open questions (`open_count`, the badge) and incoming signals (`incoming_count`) and sends
 * the open questions plus those answered inside the page's observation window — so a question the
 * owner just answered still shows up as `answered_closed` (WID-044) — each as a short row
 * (first line, no context), alongside the Incoming queue of sources before analysis (COM-3097).
 * A failed `inbox` call rejects, so the counter keeps showing what it showed before, never an
 * empty-feed 0 (CON-085). */
async function loadQuestionItems(mcp: McpClient): Promise<{
  items: OwnerInboxSourceItem[];
  openCount: number | null;
  teamCount: number | null;
  incoming: IncomingSignalItem[];
  incomingCount: number | null;
}> {
  const r = await mcp.callToolJson<InboxFeedResult>("inbox", { answered_since: answeredSince(), include_handled: true, include_team: true });
  // Only the server's owner-audience count is trusted; a bare `open_count`
  // includes team questions, so then the badge counts the rows' audience.
  const ownerCount = r.open_count_owner;
  return {
    items: (r.questions ?? []).map(toQuestionItem),
    openCount: typeof ownerCount === "number" ? ownerCount : null,
    teamCount: typeof r.open_count_team === "number" ? r.open_count_team : null,
    incoming: (r.incoming ?? []).map(toIncomingSignalItem),
    incomingCount: typeof r.incoming_count === "number" ? r.incoming_count : null,
  };
}

interface OwnerInboxSnapshot {
  items: OwnerInboxSourceItem[];
  /** Active count from the server's `open_count` plus the active items of
   * the plugin sources; `null` when the server sent no count. */
  activeCount: number | null;
  /** Open team-audience questions and gates; `null` when the server sent no count. */
  teamCount: number | null;
  /** Raw Incoming signals projected from the same `inbox` feed answer (COM-3097). */
  incoming: IncomingSignalItem[];
  /** Server's `incoming_count`; `null` when the server sent no count. */
  incomingCount: number | null;
}

async function loadOwnerInboxItems(mcp: McpClient): Promise<OwnerInboxSnapshot> {
  const [questions, ...extra] = await Promise.all([
    loadQuestionItems(mcp),
    ...proSources.map((source) => source(mcp).catch(() => [] as OwnerInboxSourceItem[])),
  ]);
  const extraItems = extra.flat();
  const items = [...questions.items, ...extraItems].sort((a, b) =>
    (b.timestamp ?? "").localeCompare(a.timestamp ?? ""),
  );
  const activeCount =
    questions.openCount === null ? null : questions.openCount + countOwnerInboxItems(extraItems).activeCount;
  // The «Team questions (N)» chip (WID-046) shows the server's
  // `open_count_team` of the same answer (CON-086); without one, the team rows.
  const teamCount = questions.teamCount ?? countOwnerInboxItems(items).teamCount;
  return {
    items,
    activeCount,
    teamCount,
    incoming: questions.incoming,
    incomingCount: questions.incomingCount,
  };
}

/** Full questions read so far, by id — a row's text and options as stored. */
const fullQuestions = new Map<string, Promise<OwnerInboxQuestion>>();

export interface OwnerInboxQuestion {
  id: string;
  text: string;
  options?: string[];
  answer?: string;
  context?: Record<string, unknown>;
}

/** One question in full (`get_question`), for the row the owner opened —
 * the feed itself only carries its first line. Read once per id. */
export function loadOwnerInboxQuestion(mcp: McpClient, id: string): Promise<OwnerInboxQuestion> {
  const cached = fullQuestions.get(id);
  if (cached) return cached;
  const pending = mcp
    .callToolJson<{ status?: string; message?: string; question?: QuestionRow & { answer?: string; context?: Record<string, unknown> } }>(
      "get_question",
      { question_id: id },
    )
    .then((r) => {
      if (!r.question) throw new Error(r.message ?? `Question ${id} not found`);
      return {
        id,
        text: r.question.question ?? "",
        options: r.question.options,
        answer: r.question.answer,
        context: r.question.context,
      };
    });
  pending.catch(() => fullQuestions.delete(id));
  fullQuestions.set(id, pending);
  return pending;
}

/** Journal bursts (a running pipeline) collapse into one reload per window. */
const JOURNAL_COALESCE_MS = 1000;

export interface OwnerInboxItemsResult {
  items: ClassifiedOwnerInboxItem[];
  /** `undefined` until the first inbox answer arrived — never 0 then. */
  activeCount: number | undefined;
  /** Decisions stream rows (owner decisions, COM-3097). */
  decisions: ClassifiedOwnerInboxItem[];
  /** Decisions stream counter (`undefined` while pending, COM-3097). */
  decisionsCount: number | undefined;
  /** Incoming stream rows projected from the single `inbox` response (COM-3097). */
  incoming: IncomingSignalItem[];
  /** Incoming stream counter (`undefined` while pending, COM-3097). */
  incomingCount: number | undefined;
  /** Structured Decisions and Incoming streams with their own counters (COM-3097). */
  streams: OwnerInboxStreams;
  /** Open questions and gates addressed to the team (not in `activeCount`);
   * `undefined` until the first inbox answer arrived. */
  teamCount: number | undefined;
  /** The open team-audience rows (WID-046 «Team questions» chip, CON-086);
   * each keeps the `audience` of its feed item. Never part of `items`. */
  teamItems: ClassifiedOwnerInboxItem[];
  /** True until the first inbox answer arrived (WID-082: no number while pending). */
  pending: boolean;
  /** CON-168: the message of a failed `inbox` call while no answer has arrived yet. */
  error: string | null;
  /** Re-read the sources now, in every mounted consumer — what a caller
   * calls after acting on an item (COM-177). */
  refresh: () => void;
}

/** No feed request sooner than this after the previous one started, unless
 * the owner acted on an item (`refresh()`). A running pipeline writes
 * journal events every few seconds; each burst used to cost a reload. */
export const OWNER_INBOX_MIN_RELOAD_MS = 5000;

/** One shared snapshot + one in-flight load for every mounted consumer, so
 * the Owner Inbox list and the App bar badge always render the same items
 * (and a page load costs one feed request, not one per consumer). */
let sharedItems: OwnerInboxSourceItem[] = [];
let sharedActiveCount: number | null = null;
let sharedTeamCount: number | null = null;
let sharedIncoming: IncomingSignalItem[] = [];
let sharedIncomingCount: number | null = null;
let sharedLoaded = false;
let sharedError: string | null = null;
let inflight: Promise<void> | null = null;
/** A `refresh()` arrived mid-flight: reload as soon as it lands. */
let refreshQueued = false;
/** A journal change arrived mid-flight: reload, within the interval. */
let revalidateQueued = false;
let lastLoadAt = 0;
let deferredTimer: ReturnType<typeof setTimeout> | null = null;
let sharedMcp: McpClient | null = null;
const subscribers = new Set<() => void>();

/** @implements CON-085 — a failed feed load keeps the last snapshot (or
 * keeps the counter pending on the first load) instead of painting 0. */
function startLoad(mcp: McpClient): void {
  if (deferredTimer) {
    clearTimeout(deferredTimer);
    deferredTimer = null;
  }
  lastLoadAt = Date.now();
  if (!sharedLoaded && sharedError) {
    sharedError = null;
    for (const notify of [...subscribers]) notify();
  }
  inflight = loadOwnerInboxItems(mcp)
    .then(
      (result) => {
        sharedItems = result.items;
        sharedActiveCount = result.activeCount;
        sharedTeamCount = result.teamCount;
        sharedIncoming = result.incoming;
        sharedIncomingCount = result.incomingCount;
        sharedLoaded = true;
        sharedError = null;
        for (const notify of [...subscribers]) notify();
      },
      (e: unknown) => {
        // CON-168: before the first answer a failure is shown, not left as endless loading.
        sharedError = e instanceof Error ? e.message : String(e);
        for (const notify of [...subscribers]) notify();
      },
    )
    .finally(() => {
      inflight = null;
      if (!sharedMcp) return;
      if (refreshQueued) {
        refreshQueued = revalidateQueued = false;
        startLoad(sharedMcp);
      } else if (revalidateQueued) {
        revalidateQueued = false;
        revalidate(sharedMcp);
      }
    });
}

/** A consumer mounted: it needs the snapshot, not a newer one. The first
 * load starts here; a later consumer shares the in-flight load or the
 * snapshot the mounted ones already keep current. Only a consumer mounting
 * alone onto a snapshot older than the interval (nobody kept it current)
 * loads again. Called after the consumer has subscribed. */
function ensureLoaded(mcp: McpClient): void {
  sharedMcp = mcp;
  if (inflight) return;
  const othersMounted = subscribers.size > 1;
  if (sharedLoaded && (othersMounted || Date.now() - lastLoadAt < OWNER_INBOX_MIN_RELOAD_MS)) return;
  startLoad(mcp);
}

/** The sources may have changed (journal event): reload, but never sooner
 * than `OWNER_INBOX_MIN_RELOAD_MS` after the previous load — a change
 * inside the interval is picked up by one load at its end. */
function revalidate(mcp: McpClient): void {
  sharedMcp = mcp;
  if (inflight) {
    revalidateQueued = true;
    return;
  }
  if (deferredTimer) return;
  const wait = lastLoadAt + OWNER_INBOX_MIN_RELOAD_MS - Date.now();
  if (wait <= 0) {
    startLoad(mcp);
    return;
  }
  deferredTimer = setTimeout(() => {
    deferredTimer = null;
    if (sharedMcp) revalidate(sharedMcp);
  }, wait);
}

/** The owner acted on an item: reload now, interval or not. */
function refreshOwnerInboxItems(): void {
  if (!sharedMcp) return;
  if (inflight) {
    refreshQueued = true;
    return;
  }
  startLoad(sharedMcp);
}

/** Test seam: forget the shared snapshot, as a fresh page load would. */
export function resetOwnerInboxSnapshot(): void {
  if (deferredTimer) clearTimeout(deferredTimer);
  if (journalTimer) clearTimeout(journalTimer);
  deferredTimer = journalTimer = null;
  sharedItems = [];
  sharedActiveCount = null;
  sharedTeamCount = null;
  sharedIncoming = [];
  sharedIncomingCount = null;
  sharedLoaded = false;
  sharedError = null;
  inflight = null;
  refreshQueued = revalidateQueued = false;
  lastLoadAt = 0;
  fullQuestions.clear();
}

let journalTimer: ReturnType<typeof setTimeout> | null = null;

/** @implements REQ-073 — many journal events, one reload per data source. */
function scheduleRevalidate(): void {
  if (journalTimer) return;
  journalTimer = setTimeout(() => {
    journalTimer = null;
    if (sharedMcp) revalidate(sharedMcp);
  }, JOURNAL_COALESCE_MS);
}

/** @implements COM-176 @implements WID-048 @implements WID-082 @implements COM-1012 @implements COM-3097
 * Loads the merged, classified set of pending-owner items and the Incoming
 * signal stream from the single `inbox` response; reloads on journal change.
 * `activeCount` is the server's `open_count_owner` plus active plugin rows;
 * team and gate rows never raise it; all stream counts are `undefined` and
 * `pending` holds until the feed answers. */
export function useOwnerInboxItems(live = true): OwnerInboxItemsResult {
  const mcp = useMcp();
  const [items, setItems] = useState<OwnerInboxSourceItem[]>(sharedItems);
  const [serverCount, setServerCount] = useState<number | null>(sharedActiveCount);
  const [serverTeamCount, setServerTeamCount] = useState<number | null>(sharedTeamCount);
  const [incoming, setIncoming] = useState<IncomingSignalItem[]>(sharedIncoming);
  const [serverIncomingCount, setServerIncomingCount] = useState<number | null>(sharedIncomingCount);
  const [loaded, setLoaded] = useState(sharedLoaded);
  const [error, setError] = useState<string | null>(sharedError);
  // @implements REQ-417 — a view that does not show the inbox (live=false) reads it once
  // and does not re-read on every journal burst.
  useSseEvents({ onJournalEvent: live ? scheduleRevalidate : () => {} });

  useEffect(() => {
    const sync = () => {
      setItems(sharedItems);
      setServerCount(sharedActiveCount);
      setServerTeamCount(sharedTeamCount);
      setIncoming(sharedIncoming);
      setServerIncomingCount(sharedIncomingCount);
      setLoaded(sharedLoaded);
      setError(sharedError);
    };
    subscribers.add(sync);
    sync();
    ensureLoaded(mcp);
    // Opening the inbox after a stretch of non-live views: catch up once.
    if (live && sharedLoaded) revalidate(mcp);
    return () => {
      subscribers.delete(sync);
    };
  }, [mcp, live]);

  const { items: classified, activeCount: classifiedCount, teamCount: classifiedTeam } = countOwnerInboxItems(items);
  // The badge is the server's owner-audience count when it sent one, else
  // the classified rows (audience read off each feed item). Before the feed
  // answered there is no count at all, not 0 (COM-176.count).
  const activeCount = loaded ? (serverCount ?? classifiedCount) : undefined;
  const teamCount = loaded ? (serverTeamCount ?? classifiedTeam) : undefined;
  // @implements COM-3097 — project Decisions and Incoming streams from the single inbox snapshot.
  const streams = selectInboxStreams({
    decisionsItems: classified,
    decisionsCount: activeCount,
    incomingItems: incoming,
    incomingCount: serverIncomingCount ?? undefined,
    loaded,
  });

  // Consumers get the listed rows only; none of them filters on its own.
  const teamItems = classified.filter((item) => item.kind !== "answered_closed" && isTeamItem(item));
  return {
    items: streams.decisions.items,
    activeCount: streams.decisions.count,
    decisions: streams.decisions.items,
    decisionsCount: streams.decisions.count,
    incoming: streams.incoming.items,
    incomingCount: streams.incoming.count,
    streams,
    teamCount,
    teamItems,
    pending: !loaded,
    error: loaded ? null : error,
    refresh: refreshOwnerInboxItems,
  };
}
