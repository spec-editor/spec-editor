"use client";

/**
 * @implements screen-owner-inbox
 * @implements WID-044
 * @implements WID-079
 * @implements WID-164
 * @implements REQ-055
 * @implements CON-148
 * @implements REQ-406 — details dock beside the list through RightDetailPanel.
 *
 * Owner Inbox — the first screen the owner sees after sign-in. It answers
 * "what is waiting on my decision right now" as a single list, without
 * navigating into Pipeline/Agents/Runs/Delivery.
 *
 * WID-045: an item's `actions`, the optional `actionForm` an action needs
 * first (the Answer input) and the `actionError` a failed action leaves
 * behind all come from the caller (`views/inbox/OwnerInboxView.tsx`, which
 * runs them through the shared actions module) — this screen only renders
 * them in the row or its open panel; an error never removes the item.
 *
 * Layout: the list fills the main area; details dock in the shell's right panel,
 * reusing the same `InboxDetailsPanel`/`InboxItemDetails` contract as the
 * row actions themselves. Both the row and the panel render an item's
 * `actions` through the shared `InboxRowActions`, so Approve/Reject/Answer/
 * Retry/Refine behave identically in either place — and since the panel's
 * item is looked up from the same `items` array the row renders from, an
 * action that updates that array (via the caller re-rendering with new
 * props) updates the row and the open panel in the same pass.
 *
 * List highlight (`highlightedId`) and panel visibility (`panelItemId`) are
 * tracked separately per WID-047: Up/Down only move the row highlight,
 * while a mouse click or Enter is what opens the side panel. Once the panel
 * is open it stays bound to the highlight, so further Up/Down keeps it in
 * sync. Esc/close only clears `panelItemId` and returns focus to the list
 * — the row highlight (and thus the list selection) survives the close.
 *
 * `initialSelectedId`/`onSelectionChange` (SCR-019, wired by
 * `views/inbox/OwnerInboxView.tsx`) are the deep-link half of this screen's
 * routing contract: a `?view=inbox&element=<id>` link opens that row's
 * panel on mount, same as clicking it, and every later open is reported
 * back so the app-wide selection stays in sync — both optional, so nothing
 * changes for a caller (this file's own tests included) that omits them.
 *
 * WID-046: the `InboxFilterBar` above the list drives kind/source filtering
 * (`views/inbox/inboxFilters.ts`) with its state persisted to the URL
 * (`views/inbox/inboxFilterUrl.ts`), so a copied link or a page refresh
 * reproduces the same filters. Filtering is keyed off each item's optional
 * `filterKind`/`sourceKind` — an item that omits `filterKind` (e.g. this
 * file's own pre-WID-046 tests) is never hidden by the kind filter, so
 * callers that don't populate it see unfiltered behavior.
 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { uiText } from "@/config/uiPresentation";
import { RightDetailPanel } from "@/layout/RightDetailPanel";
import { InboxDetailsPanel } from "../../views/inbox/InboxDetailsPanel";
import { InboxFilterBar } from "../../views/inbox/InboxFilterBar";
import { InboxRowActions } from "../../views/inbox/InboxRowActions";
import type { InboxItemDetails } from "../../views/inbox/inboxDetails";
import type { InboxProposal } from "../../shell/ownerInboxSelector";
import {
  filterInboxRows,
  getAvailableInboxSourceKinds,
  type InboxFilterableRow,
  type InboxFilterKind,
  type InboxSourceKind,
} from "../../views/inbox/inboxFilters";
import { useInboxFilterUrlState } from "../../views/inbox/inboxFilterUrl";
import { inboxRowParts, resolveRowElementColumn } from "../../views/inbox/inboxRowParts";
import { formatWhen } from "@/views/board/DeliveryColumns";

/** @implements CON-083 — every element/source id in the summary is a link that opens that element. */
const SUMMARY_ID_RE = /([A-Z]{2,}-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*)/g;
function linkedSummary(text: string, openElement: (id: string) => void) {
  const out: ReactNode[] = [];
  let last = 0;
  for (const m of text.matchAll(SUMMARY_ID_RE)) {
    const at = m.index ?? 0;
    if (at > last) out.push(text.slice(last, at));
    out.push(
      <a
        key={`${at}-${m[1]}`}
        className="owner-inbox-screen-row-summary-link"
        href="#"
        onClick={(e) => {
          e.preventDefault();
          openElement(m[1]);
        }}
      >
        {m[1]}
      </a>,
    );
    last = at + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

export interface OwnerInboxItem extends InboxItemDetails {
  /** Operator-on-duty proposal shown under the row (COM-1569). */
  proposal?: InboxProposal;
  /** Whom the feed item is addressed to (CON-086); a team row is listed only behind the WID-046 chip. */
  audience?: "owner" | "team";
  /** Short label for the list row; falls back to `kind` when omitted. */
  title?: string;
  /** Kind used by the WID-046 filter bar; omit to keep this item unaffected by the kind filter. */
  filterKind?: InboxFilterKind;
  /** SRC-BUG-801: handled by an agent; hidden unless the filter bar shows them. */
  handled?: boolean;
  /** Source used by the WID-046 filter bar. */
  sourceKind?: InboxSourceKind;
  /** Row-level source label (run / agent / delivery element name), per WID-044. */
  sourceLabel?: string;
  /** Element ids the question context names (COM-2575). */
  elementIds?: string[];
  /** ISO timestamp the row is sorted and displayed by, per WID-044. */
  timestamp?: string;
  /** Spend attributed to the row, already formatted; a dash when unknown. */
  cost?: string;
  /** Feature the row belongs to; a dash when unknown. */
  feature?: string;
}

/** Row date; a dash when the timestamp is unknown. */
function formatRowDate(iso?: string): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "—" : formatWhen(d.toISOString());
}

/** How long an open row has been waiting; a dash when unknown or already closed. */
function formatRowWait(iso?: string, status?: string): string {
  if (!iso || (status && status !== "open")) return "—";
  const ms = Date.now() - new Date(iso).getTime();
  if (Number.isNaN(ms) || ms < 0) return "—";
  const min = Math.floor(ms / 60_000);
  if (min < 60) return `${min} min`;
  const h = Math.floor(min / 60);
  return h < 48 ? `${h} h` : `${Math.floor(h / 24)} d`;
}

const PHONE_INBOX_MEDIA_QUERY = "(max-width: 650px)";

/** @implements WID-164 — matches phone-width viewports (<= 650px) for single-column Owner Inbox. */
function useIsPhoneViewport(): boolean {
  const [isPhone, setIsPhone] = useState(false);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mql = window.matchMedia(PHONE_INBOX_MEDIA_QUERY);
    const sync = () => setIsPhone(mql.matches);
    sync();
    mql.addEventListener?.("change", sync);
    return () => mql.removeEventListener?.("change", sync);
  }, []);

  return isPhone;
}

/**
 * @implements WID-164 — single-column phone-width Owner Inbox surface: shows
 * either the open questions list or the full details of the selected question
 * with its evidence links and desktop answer choices, with no overlapping panels.
 */
function PhoneInboxSurface({
  detail,
  onClose,
  children,
}: {
  detail: ReactNode | null;
  onClose: () => void;
  children: ReactNode;
}) {
  return (
    <div className="owner-inbox-phone" data-spec-id="WID-164" data-testid="phone-inbox">
      {detail ? (
        <div className="owner-inbox-phone-detail" data-testid="phone-inbox-detail">
          <div className="owner-inbox-phone-bar">
            <button
              type="button"
              className="owner-inbox-phone-back"
              data-testid="phone-inbox-back"
              onClick={onClose}
            >
              ← Back to Inbox
            </button>
          </div>
          {detail}
        </div>
      ) : (
        children
      )}
    </div>
  );
}

/** @implements WID-047 — adds the element link, plan and failed criteria read from the item's text. */
function withRowParts(item: OwnerInboxItem, openElement: (id: string) => void): OwnerInboxItem {
  const parts = inboxRowParts(item.title ?? item.kind, item.text);
  const primaryElementId = parts.elementId ?? item.elementIds?.[0];
  return {
    ...item,
    element:
      item.element ??
      (primaryElementId
        ? { label: primaryElementId, onOpen: () => openElement(primaryElementId) }
        : undefined),
    planId: parts.planId,
    failedCriteria: parts.failedCriteria,
  };
}

export interface OwnerInboxScreenProps {
  items: OwnerInboxItem[];
  /** Open owner-audience questions (`open_count_owner`), for the list header (CON-086). */
  ownerCount?: number;
  /** Row to open on mount — a deep-linked selection. Only read once, on
   * mount; later changes are driven by this screen's own keyboard/click
   * handling, same as every other registered view. */
  initialSelectedId?: string | null;
  /** Notified whenever the open row changes (click, Enter, or Up/Down
   * while the panel is already open). */
  onSelectionChange?: (id: string) => void;
  /** Opens a non-row id (COM-*, SRC-*, PLAN-*) linked from a question's text (COM-580). */
  resolveId?: (id: string) => (() => void) | null;
  /** Selects the element a row is about (CON-083's element link). */
  onOpenElement?: (id: string) => void;
  /** Open team-audience rows, listed only while the WID-046 «Team questions (N)» chip is selected. */
  teamItems?: OwnerInboxItem[];
  /** `open_count_team` (CON-086), the N of the WID-046 chip; the chip is hidden while undefined. */
  teamCount?: number;
}

export function OwnerInboxScreen({ items: ownerItems, ownerCount, initialSelectedId, onSelectionChange, resolveId, onOpenElement, teamItems, teamCount }: OwnerInboxScreenProps) {
  const [filters, setFilters] = useInboxFilterUrlState();
  /** @implements WID-046 — the «Team and technical (N)» chip adds the team rows; its flag lives in the page address. */
  const showTeam = filters.team;
  const setShowTeam = (show: boolean) => setFilters({ ...filters, team: show });
  const items = useMemo(
    () => (showTeam && teamItems ? [...ownerItems, ...teamItems] : ownerItems),
    [showTeam, ownerItems, teamItems],
  );
  const isPhone = useIsPhoneViewport();
  const [highlightedId, setHighlightedId] = useState<string | null>(initialSelectedId ?? null);
  const [panelItemId, setPanelItemId] = useState<string | null>(initialSelectedId ?? null);
  const listRef = useRef<HTMLDivElement | null>(null);
  const pendingListFocusRef = useRef(false);
  const openElement = (id: string) => onOpenElement?.(id);
  const rawPanelItem = items.find((item) => item.id === panelItemId) ?? null;
  const panelItem: OwnerInboxItem | null = rawPanelItem && withRowParts(rawPanelItem, openElement);


  const filterableRows: InboxFilterableRow[] = useMemo(
    () =>
      items
        .filter((item): item is OwnerInboxItem & { filterKind: InboxFilterKind } => item.filterKind != null)
        .map((item) => ({ id: item.id, kind: item.filterKind, sourceKind: item.sourceKind, handled: item.handled })),
    [items],
  );
  const availableSources = useMemo(() => getAvailableInboxSourceKinds(filterableRows), [filterableRows]);
  const visibleFilterableIds = useMemo(
    () => new Set(filterInboxRows(filterableRows, filters).rows.map((row) => row.id)),
    [filterableRows, filters],
  );
  /** @implements WID-044 — exactly the rows the shared selector returned (newest first), minus the filter bar's hides. */
  const visibleItems = useMemo(
    () =>
      items.filter(
        (item) =>
          (showTeam || item.audience !== "team") &&
          (item.filterKind == null || visibleFilterableIds.has(item.id)),
      ),
    [items, showTeam, visibleFilterableIds],
  );

  useEffect(() => {
    if (panelItemId !== null) onSelectionChange?.(panelItemId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [panelItemId]);

  const moveHighlight = (delta: 1 | -1) => {
    if (visibleItems.length === 0) return;
    const currentIndex = visibleItems.findIndex((item) => item.id === highlightedId);
    const nextIndex =
      currentIndex === -1
        ? delta === 1
          ? 0
          : visibleItems.length - 1
        : (currentIndex + delta + visibleItems.length) % visibleItems.length;
    const nextId = visibleItems[nextIndex].id;
    setHighlightedId(nextId);
    if (panelItemId !== null) setPanelItemId(nextId);
  };

  const openHighlighted = () => {
    if (highlightedId !== null) {
      setPanelItemId(highlightedId);
    } else if (visibleItems.length > 0) {
      setHighlightedId(visibleItems[0].id);
      setPanelItemId(visibleItems[0].id);
    }
  };

  const onListKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      moveHighlight(1);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      moveHighlight(-1);
    } else if (e.key === "Enter") {
      e.preventDefault();
      openHighlighted();
    }
  };

  const selectRow = (id: string) => {
    setHighlightedId(id);
    setPanelItemId(id);
  };

  // @implements WID-164 — close detail panel; on phone single-column layout,
  // return to the list view and restore focus once the list mounts.
  const closePanel = () => {
    setPanelItemId(null);
    if (listRef.current) {
      listRef.current.focus();
    } else {
      pendingListFocusRef.current = true;
    }
  };

  useEffect(() => {
    if (panelItemId === null && pendingListFocusRef.current && listRef.current) {
      pendingListFocusRef.current = false;
      listRef.current.focus();
    }
  }, [panelItemId, isPhone]);

  // @implements WID-164 — when an answered question leaves the open list on
  // phone width, return from the single-column detail view to the open list.
  useEffect(() => {
    if (!isPhone || panelItemId === null) return;
    if (!visibleItems.some((item) => item.id === panelItemId)) {
      setPanelItemId(null);
    }
  }, [isPhone, panelItemId, visibleItems]);

  const filterBar = (
    <InboxFilterBar
      filters={filters}
      onChange={setFilters}
      availableSources={availableSources}
      visibleCount={visibleItems.length}
      totalCount={items.length}
      ownerCount={ownerCount}
      teamCount={teamCount}
      showTeam={showTeam}
      onShowTeamChange={setShowTeam}
    />
  );

  const listView = (
    <div
      ref={listRef}
      data-spec-id="WID-044"
      className="owner-inbox-screen-list"
      role="listbox"
      aria-label="Owner Inbox"
      tabIndex={0}
      onKeyDown={onListKeyDown}
    >
      {visibleItems.length === 0 ? (
        <div className="owner-inbox-screen-empty">{uiText("inboxEmpty")}</div>
      ) : (
        visibleItems.map((item) => {
          const parts = inboxRowParts(item.title ?? item.kind, item.text);
          const rowElementIds = resolveRowElementColumn(item.elementIds, parts.elementId);
          return (
          <div
            key={item.id}
            data-spec-id="CON-083"
            data-question-id={item.filterKind === "question" || item.filterKind === "answered-closed" ? item.id : undefined}
            role="option"
            aria-selected={item.id === highlightedId}
            data-type={item.filterKind}
            data-source={item.sourceKind}
            data-audience={item.audience ?? "owner"}
            className={
              item.id === highlightedId
                ? "owner-inbox-screen-row owner-inbox-screen-row-selected"
                : "owner-inbox-screen-row"
            }
            onClick={(e) => {
              if ((e.target as HTMLElement).closest("a, button, input, textarea, select")) return;
              selectRow(item.id);
            }}
          >
            <div className="owner-inbox-screen-row-main">
              <span
                className={
                  item.filterKind
                    ? `owner-inbox-screen-row-kind owner-inbox-screen-row-kind-${item.filterKind}`
                    : "owner-inbox-screen-row-kind"
                }
                data-testid="inbox-row-kind"
              >
                {item.kind}
              </span>
              <span className="owner-inbox-screen-row-source">{item.sourceLabel ?? ""}</span>
              {/* @implements COM-2575 — ids from the question context; a dash only when it names none. */}
              <span className="owner-inbox-screen-row-elements" data-testid="inbox-row-element">
                {rowElementIds.length === 0
                  ? "—"
                  : rowElementIds.map((id) => (
                      <a
                        key={id}
                        className="owner-inbox-screen-row-element"
                        href="#"
                        onClick={(e) => {
                          e.preventDefault();
                          openElement(id);
                        }}
                      >
                        {id}
                      </a>
                    ))}
              </span>
              <span className="owner-inbox-screen-row-id">{item.id}</span>
              {parts.routing.length > 0 && (
                <span className="owner-inbox-screen-row-chip" data-spec-id="CON-084">
                  {parts.routing.map((t) => t.replace(/[:=]/g, " · ")).join(" · ")}
                </span>
              )}
              <span
                className="owner-inbox-screen-row-title owner-inbox-screen-row-text"
                data-testid="inbox-row-summary"
                title={parts.title}
                style={isPhone ? undefined : { flex: "1 1 0", minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
              >
                {linkedSummary(parts.title, openElement)}
              </span>
              <span className="owner-inbox-screen-row-status">{item.status}</span>
              <span className="owner-inbox-screen-row-time" data-testid="inbox-row-date" data-spec-id="CON-148">{formatRowDate(item.timestamp)}</span>
              <span className="owner-inbox-screen-row-wait" data-testid="inbox-row-wait" data-spec-id="CON-148">{formatRowWait(item.timestamp, item.status)}</span>
              <span className="owner-inbox-screen-row-cost" data-testid="inbox-row-cost" data-spec-id="CON-148">{item.cost ?? "—"}</span>
              <span className="owner-inbox-screen-row-feature" data-testid="inbox-row-feature" data-spec-id="CON-148">{item.feature ?? "—"}</span>
              {item.actions && item.actions.length > 0 && item.id !== panelItemId && (
                <InboxRowActions
                  actions={item.actions}
                  containerClassName="owner-inbox-screen-row-actions"
                  actionClassName="owner-inbox-screen-row-action"
                  stopPropagation
                />
              )}
            </div>
            {item.proposal && (
              <div className="owner-inbox-screen-row-proposal" data-spec-id="CON-083" data-testid="inbox-proposal">
                <span data-testid="inbox-proposal-actor">{item.proposal.actor ?? "agent:operator-on-duty"}</span>
                {" proposes "}
                <strong data-testid="inbox-proposal-answer">{item.proposal.answer}</strong>
                {` (${item.proposal.class})`}
                {!!item.proposal.evidence?.length && <ul data-testid="inbox-proposal-evidence">
                  {(item.proposal.evidence ?? []).map((e, i) => (
                    <li key={i}>{Object.values(e).join(" · ")}</li>
                  ))}
                </ul>}
              </div>
            )}
            {item.actionForm && item.id !== panelItemId && (
              <div className="owner-inbox-screen-row-form" onClick={(e) => e.stopPropagation()}>
                {item.actionForm}
              </div>
            )}
            {item.actionError && item.id !== panelItemId && (
              <div className="owner-inbox-screen-row-error" role="alert">
                ⚠️ {item.actionError}
              </div>
            )}
          </div>
          );
        })
      )}
    </div>
  );

  const detailsPanel = panelItem ? (
    <InboxDetailsPanel
      item={panelItem}
      onClose={closePanel}
      resolveId={(id) => (items.some((i) => i.id === id) ? () => selectRow(id) : resolveId?.(id) ?? null)}
    />
  ) : null;

  if (isPhone) {
    return (
      <div
        className={
          panelItem
            ? "owner-inbox-screen owner-inbox-screen--phone owner-inbox-screen--phone-detail"
            : "owner-inbox-screen owner-inbox-screen--phone"
        }
        data-spec-id="SCR-019"
      >
        <PhoneInboxSurface detail={detailsPanel} onClose={closePanel}>
          {filterBar}
          {listView}
          <InboxDetailsPanel item={null} onClose={closePanel} />
        </PhoneInboxSurface>
      </div>
    );
  }

  return (
    <div className="owner-inbox-screen" data-spec-id="SCR-019">
      {filterBar}
      {listView}

      {detailsPanel ? (
        <RightDetailPanel minMainWidth={400}>
          {detailsPanel}
        </RightDetailPanel>
      ) : (
        <InboxDetailsPanel item={null} onClose={closePanel} />
      )}
    </div>
  );
}
