"use client";

/**
 * views/board/IncomingBacklogBreakdown.tsx — categorized breakdown of draft
 * sources waiting before analysis for the Queues & Incoming summary panel.
 *
 * Groups draft sources waiting before analysis into four categories:
 * - Human/Feature Sources
 * - Split Child Sources
 * - SRC-BUG-* Bugs
 * - Auto-Audit Findings
 *
 * Displays approved vs unapproved counts per category and provides one-click
 * filters to narrow the displayed draft sources. Reads source records from the
 * shared project element list + element_attributes and the inbox incoming
 * stream endpoint.
 *
 * @implements CON-218
 * @implements CON-218.render_incoming_backlog_breakdown
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { ErrorBanner, LoadingState } from "@/components/ui";
import { fetchElementList, reloadElementList } from "@/mcp/elementList";
import { useMcp } from "@/mcp/McpContext";
import { useSelection } from "@/shell/selection";
import { colors, font, radii, spacing } from "@/styles/theme";

export const INCOMING_BACKLOG_CATEGORIES = [
  "human_feature",
  "split_child",
  "src_bug",
  "auto_audit",
] as const;

export type IncomingBacklogCategory = (typeof INCOMING_BACKLOG_CATEGORIES)[number];

export const INCOMING_BACKLOG_CATEGORY_LABELS: Record<IncomingBacklogCategory, string> = {
  human_feature: "Human/Feature Sources",
  split_child: "Split Child Sources",
  src_bug: "SRC-BUG-* Bugs",
  auto_audit: "Auto-Audit Findings",
};

export type ApprovalFilter = "all" | "approved" | "unapproved";

export interface IncomingBacklogFilter {
  category: IncomingBacklogCategory | "all";
  approval: ApprovalFilter;
}

export interface RawSourceElementSummary {
  id: string;
  aspect?: string | null;
  element_type?: string | null;
  title?: string | null;
  status?: string | null;
  parent?: string | null;
  derived_from?: string[] | null;
  tags?: string[] | null;
  attributes?: Record<string, unknown> | null;
}

export interface IncomingStreamRow {
  id: string;
  channel?: string | null;
  sender?: string | null;
  time?: string | null;
  short_text?: string | null;
  state?: string | null;
  merged_into?: string | null;
  decline_reason?: string | null;
}

export interface IncomingDraftSourceInput extends RawSourceElementSummary {
  shortText?: string | null;
  short_text?: string | null;
  channel?: string | null;
  sender?: string | null;
  time?: string | null;
  incomingState?: string | null;
  approved?: boolean;
  owner_approved?: boolean | null;
  category?: IncomingBacklogCategory | string | null;
}

export interface IncomingDraftSourceRecord {
  id: string;
  title: string;
  shortText: string;
  parent: string | null;
  derivedFrom: string[];
  tags: string[];
  channel: string;
  sender: string;
  time: string;
  approved: boolean;
  category: IncomingBacklogCategory;
}

export interface IncomingCategorySummary {
  key: IncomingBacklogCategory;
  label: string;
  total: number;
  approved: number;
  unapproved: number;
}

export interface IncomingBacklogBreakdownProps {
  /** Optional pre-loaded draft source records (e.g. from parent panel or tests). */
  sources?: readonly IncomingDraftSourceInput[];
  /** Optional callback when an operator clicks a draft source row. */
  onSelectSource?: (sourceId: string) => void;
}

const RETIRED_PARENT_TAGS = new Set(["split_into_children", "feature_decomposed"]);
const TERMINAL_INCOMING_STATES = new Set(["declined", "merged", "turned_into_changes"]);
const TERMINAL_TRIAGE_ACTIONS = new Set(["decline", "merge"]);

const AUDIT_TAGS = new Set([
  "auto-audit",
  "auto_audit",
  "audit",
  "idle-audit",
  "idle_audit",
  "code-reviewer",
  "code_reviewer",
  "cleaned_up_micro_violation",
  "micro-violation",
  "micro_violation",
  "check",
  "consistency",
]);

const AUDIT_AUTHOR_KINDS = new Set([
  "audit",
  "auto_audit",
  "auto-audit",
  "code-reviewer",
  "code_reviewer",
  "agent",
  "engine",
  "system",
]);

const AUDIT_KINDS = new Set(["audit", "auto_audit", "auto-audit", "check"]);

const AUDIT_DETECTED_BY = new Set([
  "audit",
  "auto_audit",
  "auto-audit",
  "code_reviewer",
  "code-reviewer",
  "idle_audit",
  "idle-audit",
  "consistency",
  "consistency_check",
  "check",
  "health_check",
  "missing_links",
  "backfill_missing_links",
]);

const SPLIT_TITLE_RE = /\((?:part|uncovered)\s+SRC-[A-Z0-9-]+\)\s*$/i;
const SPLIT_PARENT_TEXT_RE = /\bParent source:\s*SRC-[A-Z0-9-]+\b/i;
const RULE_TITLE_RE = /^(?:COM|REQ|MOD|WID|CON|SCR|STE|DSC|HLS|CA|ENT|API)-\d+\b\s*(?:[:([]|—|-|\bin\b)/i;
const RULE_VIOLATION_TEXT_RE = /\bRule\s+[A-Z]+-\d+\s+is\s+violated\b/i;
const CONFIRMED_OPEN_CHECK_RE = /^Confirmed source\b.+\bhas open elements?\b/i;
const AUTO_BACKFILL_CHECK_RE =
  /^(?:Backfill missing cross-aspect links|Shipped tested elements unsettled after promotion)\b/i;

function isSourceElement(el: Pick<RawSourceElementSummary, "id" | "aspect" | "element_type">): boolean {
  if (el.aspect === "sources" || el.element_type === "source") return true;
  if (el.aspect || el.element_type) return false;
  return /^SRC-/i.test(el.id);
}

/** Determine owner approval matching COM-712 / COM-979 (`owner_approved` or `human:*` `approved_by`). */
export function isSourceApproved(input: IncomingDraftSourceInput): boolean {
  if (typeof input.approved === "boolean") return input.approved;
  if (typeof input.owner_approved === "boolean") return input.owner_approved;
  const attrs = input.attributes ?? {};
  if (attrs.owner_approved === true) return true;
  if (attrs.owner_approved === false) return false;
  const approvedBy = attrs.approved_by;
  const actor =
    typeof approvedBy === "object" && approvedBy !== null
      ? (approvedBy as Record<string, unknown>).actor
      : approvedBy;
  return typeof actor === "string" && actor.startsWith("human:");
}

/** True when a source record is a draft source still waiting before analysis. */
export function isDraftSourceWaitingBeforeAnalysis(
  source: RawSourceElementSummary,
  attrs?: Record<string, unknown> | null,
  incomingRow?: IncomingStreamRow | null,
): boolean {
  if (!source.id || !isSourceElement(source)) return false;
  const rawStatus = typeof source.status === "string" ? source.status.trim().toLowerCase() : "";
  if (rawStatus !== "" && rawStatus !== "draft") return false;

  const mergedAttrs = attrs ?? source.attributes ?? {};
  if (mergedAttrs.analysis || mergedAttrs.feature_decomposition) return false;

  const tags = (source.tags ?? []).map((t) => String(t).trim().toLowerCase());
  if (tags.some((t) => RETIRED_PARENT_TAGS.has(t))) return false;

  const triage =
    typeof mergedAttrs.incoming_triage === "object" && mergedAttrs.incoming_triage !== null
      ? (mergedAttrs.incoming_triage as Record<string, unknown>)
      : {};
  const triageAction = typeof triage.action === "string" ? triage.action.trim().toLowerCase() : "";
  if (TERMINAL_TRIAGE_ACTIONS.has(triageAction)) return false;

  const triageState = typeof triage.state === "string" ? triage.state.trim().toLowerCase() : "";
  const attrState =
    typeof mergedAttrs.incoming_state === "string" ? mergedAttrs.incoming_state.trim().toLowerCase() : "";
  const streamState = typeof incomingRow?.state === "string" ? incomingRow.state.trim().toLowerCase() : "";
  if (
    TERMINAL_INCOMING_STATES.has(streamState) ||
    TERMINAL_INCOMING_STATES.has(triageState) ||
    TERMINAL_INCOMING_STATES.has(attrState)
  ) {
    return false;
  }

  // If element status was absent (record came solely from incoming stream), require active pre-analysis state.
  if (rawStatus === "" && streamState !== "" && streamState !== "new" && streamState !== "in_analysis") {
    return false;
  }
  return true;
}

function resolveExplicitCategory(raw: unknown): IncomingBacklogCategory | null {
  if (typeof raw !== "string" || !raw.trim()) return null;
  const clean = raw.trim();
  if ((INCOMING_BACKLOG_CATEGORIES as readonly string[]).includes(clean)) {
    return clean as IncomingBacklogCategory;
  }
  for (const key of INCOMING_BACKLOG_CATEGORIES) {
    if (INCOMING_BACKLOG_CATEGORY_LABELS[key].toLowerCase() === clean.toLowerCase()) {
      return key;
    }
  }
  return null;
}

/**
 * Categorize a draft source waiting before analysis into one of the four CON-218 categories:
 * `SRC-BUG-* Bugs`, `Split Child Sources`, `Auto-Audit Findings`, or `Human/Feature Sources`.
 */
export function classifyIncomingSourceCategory(input: IncomingDraftSourceInput): IncomingBacklogCategory {
  const explicit = resolveExplicitCategory(input.category);
  if (explicit) return explicit;

  const id = String(input.id ?? "").trim();
  const title = String(input.title ?? "").trim();
  const shortText = String(input.shortText ?? input.short_text ?? "").trim();
  const parent = typeof input.parent === "string" ? input.parent.trim() : "";
  const derivedFrom = (input.derived_from ?? []).map((d) => String(d).trim()).filter(Boolean);
  const tagSet = new Set((input.tags ?? []).map((t) => String(t).trim().toLowerCase()).filter(Boolean));
  const attrs = input.attributes ?? {};

  // 1. SRC-BUG-* Bugs
  if (/^SRC-BUG-/i.test(id)) {
    return "src_bug";
  }

  // 2. Split Child Sources (oversize source split or decomposed feature child sources)
  if (
    (parent && /^SRC-/i.test(parent)) ||
    derivedFrom.some((d) => /^SRC-/i.test(d)) ||
    SPLIT_TITLE_RE.test(title) ||
    SPLIT_PARENT_TEXT_RE.test(shortText) ||
    Boolean(attrs.feature_scope || attrs.split_from || attrs.parent_source) ||
    tagSet.has("split_child") ||
    tagSet.has("split-child")
  ) {
    return "split_child";
  }

  // 3. Auto-Audit Findings (idle code-reviewer rule findings and automated model/consistency checks)
  const kind = String(attrs.kind ?? attrs.source_kind ?? "").trim().toLowerCase();
  const detectedBy = String(attrs.detected_by ?? "").trim().toLowerCase();
  const authorKind = String(attrs.author_kind ?? "").trim().toLowerCase();
  const sender = String(input.sender ?? attrs.actor ?? attrs.created_by ?? "").trim().toLowerCase();
  const channel = String(input.channel ?? "").trim().toLowerCase();

  const explicitAuditMeta =
    AUDIT_KINDS.has(kind) ||
    AUDIT_DETECTED_BY.has(detectedBy) ||
    detectedBy.includes("audit") ||
    detectedBy.includes("reviewer") ||
    Boolean(attrs.rule_id || attrs.violated_rule || attrs.tested_age_promotion_seqs) ||
    channel === "audit" ||
    channel === "auto_audit" ||
    channel === "auto-audit" ||
    channel === "code_reviewer" ||
    channel === "code-reviewer" ||
    channel === "consistency";

  if (explicitAuditMeta) {
    return "auto_audit";
  }

  if (authorKind !== "human") {
    const hasAuditTag = [...tagSet].some((t) => AUDIT_TAGS.has(t));
    const hasAuditAuthorOrSender =
      AUDIT_AUTHOR_KINDS.has(authorKind) ||
      sender.startsWith("agent:code-reviewer") ||
      sender === "code-reviewer" ||
      sender.startsWith("engine:") ||
      sender.includes("audit");
    const hasAuditPattern =
      RULE_TITLE_RE.test(title) ||
      RULE_VIOLATION_TEXT_RE.test(title) ||
      RULE_VIOLATION_TEXT_RE.test(shortText) ||
      CONFIRMED_OPEN_CHECK_RE.test(title) ||
      AUTO_BACKFILL_CHECK_RE.test(title);

    if (hasAuditTag || hasAuditAuthorOrSender || hasAuditPattern) {
      return "auto_audit";
    }
  }

  // 4. Human/Feature Sources
  return "human_feature";
}

/** Normalize raw element summaries, element attributes, and incoming stream rows into draft records. */
export function normalizeIncomingDraftSources(
  elements: readonly IncomingDraftSourceInput[],
  attributesById: Record<string, Record<string, unknown>> = {},
  incomingRows: readonly IncomingStreamRow[] = [],
): IncomingDraftSourceRecord[] {
  const incomingById = new Map<string, IncomingStreamRow>();
  for (const row of incomingRows) {
    if (row?.id) incomingById.set(row.id, row);
  }

  const nonDraftSourceIds = new Set<string>();
  const candidates: IncomingDraftSourceInput[] = [];
  const seenIds = new Set<string>();

  for (const el of elements) {
    if (!el?.id || !isSourceElement(el)) continue;
    const status = typeof el.status === "string" ? el.status.trim().toLowerCase() : "";
    if (status !== "" && status !== "draft") {
      nonDraftSourceIds.add(el.id);
      continue;
    }
    seenIds.add(el.id);
    candidates.push(el);
  }

  for (const row of incomingRows) {
    if (!row?.id || seenIds.has(row.id) || nonDraftSourceIds.has(row.id)) continue;
    const state = typeof row.state === "string" ? row.state.trim().toLowerCase() : "new";
    if (state === "new" || state === "in_analysis") {
      seenIds.add(row.id);
      candidates.push({
        id: row.id,
        aspect: "sources",
        element_type: "source",
        status: "draft",
        title: row.short_text ?? row.id,
        shortText: row.short_text ?? "",
        channel: row.channel ?? "",
        sender: row.sender ?? "",
        time: row.time ?? "",
        incomingState: row.state ?? "new",
      });
    }
  }

  const records: IncomingDraftSourceRecord[] = [];
  for (const item of candidates) {
    const incomingRow = incomingById.get(item.id);
    const mergedAttrs = {
      ...(attributesById[item.id] ?? {}),
      ...(item.attributes ?? {}),
    };
    if (!isDraftSourceWaitingBeforeAnalysis(item, mergedAttrs, incomingRow)) {
      continue;
    }
    const shortText = String(
      item.shortText ?? item.short_text ?? incomingRow?.short_text ?? item.title ?? "",
    ).trim();
    const rawTitle = String(item.title ?? incomingRow?.short_text ?? item.id).trim();
    const firstLineTitle = (rawTitle.split("\n")[0] ?? "").trim() || item.id;
    const enriched: IncomingDraftSourceInput = {
      ...item,
      title: firstLineTitle,
      shortText,
      channel: item.channel ?? incomingRow?.channel ?? "",
      sender: item.sender ?? incomingRow?.sender ?? "",
      time: item.time ?? incomingRow?.time ?? "",
      attributes: mergedAttrs,
    };
    records.push({
      id: item.id,
      title: firstLineTitle,
      shortText,
      parent: typeof item.parent === "string" && item.parent.trim() ? item.parent.trim() : null,
      derivedFrom: (item.derived_from ?? []).map((d) => String(d).trim()).filter(Boolean),
      tags: (item.tags ?? []).map((t) => String(t).trim()).filter(Boolean),
      channel: String(enriched.channel ?? ""),
      sender: String(enriched.sender ?? ""),
      time: String(enriched.time ?? ""),
      approved: isSourceApproved(enriched),
      category: classifyIncomingSourceCategory(enriched),
    });
  }

  return records;
}

/** Build the four-category approved vs unapproved count summaries in fixed display order. */
export function buildIncomingBacklogBreakdown(
  sources: readonly IncomingDraftSourceRecord[],
): IncomingCategorySummary[] {
  const map = new Map<IncomingBacklogCategory, { approved: number; unapproved: number }>();
  for (const key of INCOMING_BACKLOG_CATEGORIES) {
    map.set(key, { approved: 0, unapproved: 0 });
  }
  for (const src of sources) {
    const bucket = map.get(src.category);
    if (!bucket) continue;
    if (src.approved) bucket.approved += 1;
    else bucket.unapproved += 1;
  }
  return INCOMING_BACKLOG_CATEGORIES.map((key) => {
    const counts = map.get(key) ?? { approved: 0, unapproved: 0 };
    return {
      key,
      label: INCOMING_BACKLOG_CATEGORY_LABELS[key],
      total: counts.approved + counts.unapproved,
      approved: counts.approved,
      unapproved: counts.unapproved,
    };
  });
}

/** Filter normalized draft sources by active category and approval filter. */
export function filterIncomingBacklogSources(
  sources: readonly IncomingDraftSourceRecord[],
  filter: IncomingBacklogFilter,
): IncomingDraftSourceRecord[] {
  return sources.filter((src) => {
    if (filter.category !== "all" && src.category !== filter.category) return false;
    if (filter.approval === "approved" && !src.approved) return false;
    if (filter.approval === "unapproved" && src.approved) return false;
    return true;
  });
}

interface ElementListResponse {
  elements?: RawSourceElementSummary[];
}

interface AttributesResponse {
  attributes?: Record<string, Record<string, unknown>>;
}

interface InboxStreamResponse {
  incoming?: IncomingStreamRow[];
  incoming_count?: number;
}

const DEFAULT_FILTER: IncomingBacklogFilter = { category: "all", approval: "all" };

// @implements CON-218
// @implements CON-218.render_incoming_backlog_breakdown
export function renderIncomingBacklogBreakdown(props: IncomingBacklogBreakdownProps = {}) {
  return <IncomingBacklogBreakdown {...props} />;
}

// @implements CON-218
// @implements CON-218.render_incoming_backlog_breakdown
export function IncomingBacklogBreakdown(props: IncomingBacklogBreakdownProps = {}) {
  const { sources: providedSources, onSelectSource } = props;
  const mcp = useMcp();
  const { selectElement } = useSelection();

  const [loadedRecords, setLoadedRecords] = useState<IncomingDraftSourceRecord[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reloadSeq, setReloadSeq] = useState(0);
  const [filter, setFilter] = useState<IncomingBacklogFilter>(DEFAULT_FILTER);

  useEffect(() => {
    if (providedSources !== undefined) return;
    let cancelled = false;
    setError(null);

    const loadList =
      reloadSeq === 0
        ? fetchElementList<ElementListResponse>(mcp)
        : reloadElementList<ElementListResponse>(mcp);

    const loadInbox = mcp
      .callToolJson<InboxStreamResponse>("inbox", { include_handled: true, include_team: true })
      .catch(() => ({ incoming: [] as IncomingStreamRow[] }));

    void Promise.all([loadList, loadInbox])
      .then(async ([listRes, inboxRes]) => {
        const elements = Array.isArray(listRes?.elements) ? listRes.elements : [];
        const incomingRows = Array.isArray(inboxRes?.incoming) ? inboxRes.incoming : [];

        const draftIdSet = new Set<string>();
        const nonDraftIds = new Set<string>();
        for (const el of elements) {
          if (!el?.id || !isSourceElement(el)) continue;
          const st = typeof el.status === "string" ? el.status.trim().toLowerCase() : "";
          if (st === "draft") {
            if (!el.attributes) draftIdSet.add(el.id);
          } else if (st !== "") {
            nonDraftIds.add(el.id);
          }
        }
        for (const row of incomingRows) {
          if (!row?.id || nonDraftIds.has(row.id)) continue;
          const state = typeof row.state === "string" ? row.state.trim().toLowerCase() : "new";
          if (state === "new" || state === "in_analysis") {
            const existing = elements.find((e) => e.id === row.id);
            if (!existing || !existing.attributes) draftIdSet.add(row.id);
          }
        }

        const needAttrIds = [...draftIdSet];
        let attrsById: Record<string, Record<string, unknown>> = {};
        if (needAttrIds.length > 0) {
          const attrRes = await mcp.callToolJson<AttributesResponse>("element_attributes", {
            element_ids: needAttrIds,
          });
          attrsById = attrRes?.attributes ?? {};
        }

        if (!cancelled) {
          setLoadedRecords(normalizeIncomingDraftSources(elements, attrsById, incomingRows));
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : String(err));
        }
      });

    return () => {
      cancelled = true;
    };
  }, [mcp, providedSources, reloadSeq]);

  const records = useMemo<IncomingDraftSourceRecord[]>(() => {
    if (providedSources !== undefined) {
      return normalizeIncomingDraftSources(providedSources);
    }
    return loadedRecords ?? [];
  }, [providedSources, loadedRecords]);

  const breakdown = useMemo(() => buildIncomingBacklogBreakdown(records), [records]);
  const visibleSources = useMemo(() => filterIncomingBacklogSources(records, filter), [records, filter]);

  const totalApproved = useMemo(() => records.filter((r) => r.approved).length, [records]);
  const totalUnapproved = records.length - totalApproved;
  const isFiltered = filter.category !== "all" || filter.approval !== "all";

  const handleRetry = useCallback(() => {
    setLoadedRecords(null);
    setReloadSeq((n) => n + 1);
  }, []);

  const toggleCategory = useCallback((category: IncomingBacklogCategory) => {
    setFilter((prev) =>
      prev.category === category && prev.approval === "all"
        ? DEFAULT_FILTER
        : { category, approval: "all" },
    );
  }, []);

  const toggleCategoryApproval = useCallback(
    (category: IncomingBacklogCategory, approval: "approved" | "unapproved") => {
      setFilter((prev) =>
        prev.category === category && prev.approval === approval
          ? DEFAULT_FILTER
          : { category, approval },
      );
    },
    [],
  );

  const toggleGlobalApproval = useCallback((approval: ApprovalFilter) => {
    setFilter((prev) => {
      if (approval === "all") return DEFAULT_FILTER;
      return prev.category === "all" && prev.approval === approval
        ? DEFAULT_FILTER
        : { category: "all", approval };
    });
  }, []);

  const handleOpenSource = useCallback(
    (sourceId: string) => {
      if (onSelectSource) onSelectSource(sourceId);
      else selectElement(sourceId);
    },
    [onSelectSource, selectElement],
  );

  const isLoading = providedSources === undefined && loadedRecords === null && error === null;

  return (
    <section
      data-spec-id="CON-218"
      data-testid="incoming-backlog-breakdown"
      aria-label="Incoming Backlog Breakdown"
      style={{
        boxSizing: "border-box",
        minWidth: 0,
        width: "100%",
        display: "flex",
        flexDirection: "column",
        gap: spacing.md,
        padding: spacing.lg,
        background: colors.bg.panel,
        border: `1px solid ${colors.border.default}`,
        borderRadius: radii.lg,
        color: colors.text.primary,
        fontSize: font.size.md,
      }}
    >
      <header
        style={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          justifyContent: "space-between",
          gap: spacing.sm,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: spacing.md, minWidth: 0 }}>
          <h3
            style={{
              margin: 0,
              fontSize: font.size.lg,
              fontWeight: 600,
              color: colors.text.primary,
            }}
          >
            Incoming Backlog
          </h3>
          <span
            data-testid="incoming-backlog-total"
            style={{
              fontSize: font.size.sm,
              color: colors.text.secondary,
              padding: `2px ${spacing.sm}px`,
              borderRadius: radii.pill,
              border: `1px solid ${colors.border.subtle}`,
              whiteSpace: "nowrap",
            }}
          >
            {records.length} draft
          </span>
        </div>

        <div
          role="group"
          aria-label="Filter draft sources by approval"
          style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: spacing.xs }}
        >
          <button
            type="button"
            data-testid="filter-all-sources"
            aria-pressed={!isFiltered}
            onClick={() => toggleGlobalApproval("all")}
            style={{
              fontSize: font.size.sm,
              padding: `2px ${spacing.md}px`,
              borderRadius: radii.pill,
              border: `1px solid ${!isFiltered ? colors.border.accent : colors.border.subtle}`,
              background: !isFiltered ? colors.interactive.selected : "transparent",
              color: colors.text.primary,
              cursor: "pointer",
              whiteSpace: "nowrap",
            }}
          >
            All ({records.length})
          </button>
          <button
            type="button"
            data-testid="filter-all-approved"
            aria-pressed={filter.category === "all" && filter.approval === "approved"}
            onClick={() => toggleGlobalApproval("approved")}
            style={{
              fontSize: font.size.sm,
              padding: `2px ${spacing.md}px`,
              borderRadius: radii.pill,
              border: `1px solid ${
                filter.category === "all" && filter.approval === "approved"
                  ? colors.border.accent
                  : colors.border.subtle
              }`,
              background:
                filter.category === "all" && filter.approval === "approved"
                  ? colors.interactive.selected
                  : "transparent",
              color: colors.accent.success,
              cursor: "pointer",
              whiteSpace: "nowrap",
            }}
          >
            Approved ({totalApproved})
          </button>
          <button
            type="button"
            data-testid="filter-all-unapproved"
            aria-pressed={filter.category === "all" && filter.approval === "unapproved"}
            onClick={() => toggleGlobalApproval("unapproved")}
            style={{
              fontSize: font.size.sm,
              padding: `2px ${spacing.md}px`,
              borderRadius: radii.pill,
              border: `1px solid ${
                filter.category === "all" && filter.approval === "unapproved"
                  ? colors.border.accent
                  : colors.border.subtle
              }`,
              background:
                filter.category === "all" && filter.approval === "unapproved"
                  ? colors.interactive.selected
                  : "transparent",
              color: colors.accent.warning,
              cursor: "pointer",
              whiteSpace: "nowrap",
            }}
          >
            Unapproved ({totalUnapproved})
          </button>
        </div>
      </header>

      {error ? (
        <ErrorBanner message={error} onRetry={handleRetry} />
      ) : isLoading ? (
        <LoadingState source="incoming backlog" onRetry={handleRetry} />
      ) : (
        <>
          <div
            data-testid="incoming-backlog-categories"
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))",
              gap: spacing.md,
              minWidth: 0,
            }}
          >
            {breakdown.map((cat) => {
              const catSelected = filter.category === cat.key && filter.approval === "all";
              const approvedSelected = filter.category === cat.key && filter.approval === "approved";
              const unapprovedSelected = filter.category === cat.key && filter.approval === "unapproved";
              const anyInCatSelected = filter.category === cat.key;

              return (
                <div
                  key={cat.key}
                  data-testid={`incoming-category-${cat.key}`}
                  style={{
                    boxSizing: "border-box",
                    minWidth: 0,
                    display: "flex",
                    flexDirection: "column",
                    gap: spacing.sm,
                    padding: spacing.md,
                    borderRadius: radii.md,
                    border: `1px solid ${anyInCatSelected ? colors.border.accent : colors.border.subtle}`,
                    background: anyInCatSelected ? colors.interactive.hover : colors.bg.input,
                  }}
                >
                  <button
                    type="button"
                    data-testid={`filter-category-${cat.key}`}
                    aria-pressed={catSelected}
                    onClick={() => toggleCategory(cat.key)}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: spacing.sm,
                      width: "100%",
                      padding: 0,
                      border: "none",
                      background: "transparent",
                      color: colors.text.primary,
                      fontWeight: 600,
                      fontSize: font.size.md,
                      textAlign: "left",
                      cursor: "pointer",
                      minWidth: 0,
                    }}
                  >
                    <span
                      style={{
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                      }}
                    >
                      {cat.label}
                    </span>
                    <span
                      data-testid={`count-total-${cat.key}`}
                      style={{
                        fontFamily: font.mono,
                        fontSize: font.size.md,
                        color: colors.text.secondary,
                        flexShrink: 0,
                      }}
                    >
                      {cat.total}
                    </span>
                  </button>

                  <div
                    style={{
                      display: "flex",
                      flexWrap: "wrap",
                      alignItems: "center",
                      gap: spacing.xs,
                    }}
                  >
                    <button
                      type="button"
                      data-testid={`filter-${cat.key}-approved`}
                      aria-label={`${cat.label} approved (${cat.approved})`}
                      aria-pressed={approvedSelected}
                      onClick={() => toggleCategoryApproval(cat.key, "approved")}
                      style={{
                        fontSize: font.size.sm,
                        padding: `2px ${spacing.sm}px`,
                        borderRadius: radii.sm,
                        border: `1px solid ${approvedSelected ? colors.border.accent : colors.border.subtle}`,
                        background: approvedSelected ? colors.interactive.selected : "transparent",
                        color: colors.accent.success,
                        cursor: "pointer",
                        whiteSpace: "nowrap",
                      }}
                    >
                      Approved: {cat.approved}
                    </button>
                    <button
                      type="button"
                      data-testid={`filter-${cat.key}-unapproved`}
                      aria-label={`${cat.label} unapproved (${cat.unapproved})`}
                      aria-pressed={unapprovedSelected}
                      onClick={() => toggleCategoryApproval(cat.key, "unapproved")}
                      style={{
                        fontSize: font.size.sm,
                        padding: `2px ${spacing.sm}px`,
                        borderRadius: radii.sm,
                        border: `1px solid ${unapprovedSelected ? colors.border.accent : colors.border.subtle}`,
                        background: unapprovedSelected ? colors.interactive.selected : "transparent",
                        color: colors.accent.warning,
                        cursor: "pointer",
                        whiteSpace: "nowrap",
                      }}
                    >
                      Unapproved: {cat.unapproved}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>

          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: spacing.sm,
              fontSize: font.size.sm,
              color: colors.text.secondary,
            }}
          >
            <span data-testid="incoming-backlog-visible-count" aria-live="polite">
              Showing {visibleSources.length} of {records.length} draft sources
              {filter.category !== "all" ? ` · ${INCOMING_BACKLOG_CATEGORY_LABELS[filter.category]}` : ""}
              {filter.approval !== "all" ? ` · ${filter.approval}` : ""}
            </span>
            {isFiltered && (
              <button
                type="button"
                data-testid="incoming-backlog-clear-filter"
                onClick={() => setFilter(DEFAULT_FILTER)}
                style={{
                  fontSize: font.size.sm,
                  padding: `1px ${spacing.sm}px`,
                  borderRadius: radii.sm,
                  border: `1px solid ${colors.border.subtle}`,
                  background: "transparent",
                  color: colors.text.secondary,
                  cursor: "pointer",
                  whiteSpace: "nowrap",
                }}
              >
                Clear filter
              </button>
            )}
          </div>

          {visibleSources.length === 0 ? (
            <div
              data-testid="incoming-backlog-empty"
              style={{
                padding: spacing.md,
                fontSize: font.size.sm,
                color: colors.text.muted,
                border: `1px dashed ${colors.border.subtle}`,
                borderRadius: radii.md,
              }}
            >
              {records.length === 0
                ? "No draft sources waiting before analysis."
                : "No draft sources match the active filter."}
            </div>
          ) : (
            <ul
              data-testid="incoming-backlog-source-list"
              style={{
                listStyle: "none",
                margin: 0,
                padding: 0,
                display: "flex",
                flexDirection: "column",
                gap: spacing.xs,
                maxHeight: 280,
                overflowY: "auto",
                minWidth: 0,
              }}
            >
              {visibleSources.map((src) => (
                <li
                  key={src.id}
                  data-testid={`incoming-source-row-${src.id}`}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: spacing.md,
                    padding: `${spacing.xs}px ${spacing.md}px`,
                    borderRadius: radii.sm,
                    border: `1px solid ${colors.border.subtle}`,
                    background: colors.bg.input,
                    minWidth: 0,
                  }}
                >
                  <button
                    type="button"
                    data-testid={`incoming-source-select-${src.id}`}
                    onClick={() => handleOpenSource(src.id)}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: spacing.md,
                      minWidth: 0,
                      flex: 1,
                      padding: 0,
                      border: "none",
                      background: "transparent",
                      color: colors.text.primary,
                      textAlign: "left",
                      cursor: "pointer",
                      fontSize: font.size.md,
                    }}
                  >
                    <span
                      style={{
                        fontFamily: font.mono,
                        fontSize: font.size.sm,
                        color: colors.accent.primary,
                        flexShrink: 0,
                      }}
                    >
                      {src.id}
                    </span>
                    <span
                      style={{
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                        minWidth: 0,
                      }}
                    >
                      {src.title}
                    </span>
                  </button>

                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: spacing.xs,
                      flexShrink: 0,
                    }}
                  >
                    <span
                      style={{
                        fontSize: font.size.xs,
                        color: colors.text.secondary,
                        padding: `1px ${spacing.sm}px`,
                        borderRadius: radii.sm,
                        border: `1px solid ${colors.border.subtle}`,
                        whiteSpace: "nowrap",
                      }}
                    >
                      {INCOMING_BACKLOG_CATEGORY_LABELS[src.category]}
                    </span>
                    <span
                      data-testid={`incoming-source-approval-${src.id}`}
                      style={{
                        fontSize: font.size.xs,
                        color: src.approved ? colors.accent.success : colors.accent.warning,
                        padding: `1px ${spacing.sm}px`,
                        borderRadius: radii.sm,
                        border: `1px solid ${colors.border.subtle}`,
                        whiteSpace: "nowrap",
                      }}
                    >
                      {src.approved ? "Approved" : "Unapproved"}
                    </span>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  );
}
