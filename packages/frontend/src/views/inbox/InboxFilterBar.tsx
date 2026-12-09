"use client";

/**
 * @implements WID-046
 * @implements REQ-055
 *
 * The filter bar widget rendered above the Owner Inbox row list: a
 * multi-select for kind (`ALL_INBOX_FILTER_KINDS`) and a multi-select for
 * source, restricted to `availableSources` — the source kinds the caller
 * derived from the rows actually present via `getAvailableInboxSourceKinds`,
 * so a source category with no current rows never appears as a choice. Both
 * are plain checkboxes, which gives keyboard access (Tab/Space) for free.
 *
 * This component only renders the controls and reports the next
 * `InboxFilterState` via `onChange` — the actual filtering
 * (`filterInboxRows`) and the URL persistence (`useInboxFilterUrlState`)
 * live in their own modules and are driven by the caller (`OwnerInboxScreen`),
 * so the filtered-row counter shown here (`visibleCount`/`totalCount`) is
 * computed once by the caller instead of being recomputed independently.
 */
import {
  ALL_INBOX_FILTER_KINDS,
  createDefaultInboxFilterState,
  type InboxFilterKind,
  type InboxFilterState,
  type InboxSourceKind,
} from "./inboxFilters";

const KIND_LABELS: Record<InboxFilterKind, string> = {
  question: "Question",
  gate: "Gate",
  blocked: "Blocked",
  failed: "Failed",
  "answered-closed": "Answered/closed",
};

const SOURCE_LABELS: Record<InboxSourceKind, string> = {
  run: "Run",
  agent: "Agent",
  "delivery-element": "Delivery element",
};

export interface InboxFilterBarProps {
  filters: InboxFilterState;
  onChange: (next: InboxFilterState) => void;
  /** Source kinds actually present in the current row set — see `getAvailableInboxSourceKinds`. */
  availableSources: readonly InboxSourceKind[];
  visibleCount: number;
  totalCount: number;
  /** Open owner-audience questions (`open_count_owner`, CON-086), shown in the list header. */
  ownerCount?: number;
  /** Open team-audience questions (`open_count_team`, CON-086), the N of the team chip. */
  teamCount?: number;
  showTeam?: boolean;
  onShowTeamChange?: (show: boolean) => void;
}

export function InboxFilterBar({ filters, onChange, availableSources, visibleCount, totalCount, ownerCount, teamCount, showTeam = false, onShowTeamChange }: InboxFilterBarProps) {
  const toggleKind = (kind: InboxFilterKind) => {
    const nextKinds = filters.kinds.includes(kind)
      ? filters.kinds.filter((k) => k !== kind)
      : [...filters.kinds, kind];
    onChange({ ...filters, kinds: nextKinds });
  };

  const toggleSource = (source: InboxSourceKind) => {
    const nextSources = filters.sources.includes(source)
      ? filters.sources.filter((s) => s !== source)
      : [...filters.sources, source];
    onChange({ ...filters, sources: nextSources });
  };

  return (
    <div className="inbox-filter-bar" data-spec-id="WID-046">
      <fieldset className="inbox-filter-bar-group">
        <legend>Kind</legend>
        {ALL_INBOX_FILTER_KINDS.map((kind) => (
          <label key={kind} className="inbox-filter-bar-option">
            <input
              type="checkbox"
              checked={filters.kinds.includes(kind)}
              onChange={() => toggleKind(kind)}
            />
            {KIND_LABELS[kind]}
          </label>
        ))}
      </fieldset>

      <input
        type="search"
        className="inbox-filter-bar-search"
        aria-label="Search by identifier"
        placeholder="Search by ID…"
        value={filters.query}
        onChange={(e) => onChange({ ...filters, query: e.target.value })}
      />

      {availableSources.length > 0 && (
        <fieldset className="inbox-filter-bar-group">
          <legend>Source</legend>
          {availableSources.map((source) => (
            <label key={source} className="inbox-filter-bar-option">
              <input
                type="checkbox"
                checked={filters.sources.includes(source)}
                onChange={() => toggleSource(source)}
              />
              {SOURCE_LABELS[source]}
            </label>
          ))}
        </fieldset>
      )}

      <label className="inbox-filter-bar-chip" data-spec-id="CON-199" data-testid="inbox-show-handled">
        <input
          type="checkbox"
          checked={filters.handled}
          onChange={() => onChange({ ...filters, handled: !filters.handled })}
        />
        Show handled by agents
      </label>

      {teamCount !== undefined && onShowTeamChange && (
        <label className="inbox-filter-bar-chip" data-spec-id="CON-200" data-testid="inbox-team-chip">
          <input type="checkbox" checked={showTeam} onChange={() => onShowTeamChange(!showTeam)} />
          Team and technical ({teamCount})
        </label>
      )}

      <span className="inbox-filter-bar-count" data-spec-id="CON-201" aria-live="polite">
        {visibleCount} of {totalCount}
      </span>

      {ownerCount !== undefined && (
        <span className="inbox-filter-bar-owner-count" data-spec-id="CON-086" data-testid="inbox-owner-count">
          Owner questions ({ownerCount})
        </span>
      )}

      <button
        type="button"
        className="inbox-filter-bar-reset"
        onClick={() => onChange(createDefaultInboxFilterState())}
      >
        Reset filters
      </button>
    </div>
  );
}
