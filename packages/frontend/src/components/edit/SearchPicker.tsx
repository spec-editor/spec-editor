"use client";

/**
 * SearchPicker — a searchable element picker backed by the `search_elements`
 * MCP tool (task 9.6: `ElementForm`'s `parent`/`derived_from` fields,
 * `RelationshipEditor`'s "target" field). Not one of the four components
 * task 9.6 names explicitly, but lives in this same `components/edit/*`
 * directory (which the task grants as a whole) as a small shared piece —
 * both callers need the exact same "type to search, pick from a dropdown,
 * remove via a chip's ×" behavior, so it's factored out once rather than
 * duplicated.
 *
 * Single mode (`multi={false}`) keeps at most one selected id; multi mode
 * keeps a growing list. Selected ids are shown as chips; each chip's title
 * comes from `titleFor` (a lookup the caller controls — e.g. seeded from
 * `list_all_elements` for ids already known, filled in further from search
 * results as the user picks new ones) and falls back to the bare id when
 * unknown.
 */
import { useEffect, useRef, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import type { ElementSearchResult } from "@/edit/types";
import { filterSearchResults, type VisibleSearchResult } from "@/edit/archiveVisibility";

export interface SearchPickerProps {
  inputId?: string;
  value: string[];
  multi: boolean;
  placeholder?: string;
  /** ids to never offer (e.g. the element being edited itself). */
  excludeIds?: string[];
  /** Best-effort id -> title lookup for rendering chips; `onPick` reports
   * every result it saw so the caller can grow this over time. */
  titleFor?: (id: string) => string | undefined;
  onPick?: (result: ElementSearchResult) => void;
  onChange: (ids: string[]) => void;
  disabled?: boolean;
  /** @implements REQ-023 — "Show archive": include deprecated/archived
   * results (marked). Off by default; an exact-id query finds them anyway. */
  showArchive?: boolean;
}

const DEBOUNCE_MS = 250;
const MIN_QUERY_LENGTH = 1;
const RESULT_LIMIT = 8;

export function SearchPicker({
  inputId,
  value,
  multi,
  placeholder,
  excludeIds,
  titleFor,
  onPick,
  onChange,
  disabled,
  showArchive = false,
}: SearchPickerProps) {
  const mcp = useMcp();
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<VisibleSearchResult[]>([]);
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const requestSeq = useRef(0);

  useEffect(() => {
    if (timerRef.current) clearTimeout(timerRef.current);
    const trimmed = query.trim();
    if (trimmed.length < MIN_QUERY_LENGTH) {
      setResults([]);
      setLoading(false);
      return;
    }
    setLoading(true);
    timerRef.current = setTimeout(() => {
      const seq = ++requestSeq.current;
      // REQ-023: filter deprecated/archived hits before applying the limit,
      // so hidden ones don't crowd visible matches out of the dropdown.
      mcp
        .callToolJson<{ elements: ElementSearchResult[] }>("search_elements", {
          query: trimmed,
        })
        .then((r) => {
          if (seq !== requestSeq.current) return; // stale response
          setResults(filterSearchResults(r.elements || [], trimmed, { showArchive }).slice(0, RESULT_LIMIT));
        })
        .catch(() => {
          if (seq === requestSeq.current) setResults([]);
        })
        .finally(() => {
          if (seq === requestSeq.current) setLoading(false);
        });
    }, DEBOUNCE_MS);
    return () => {
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, [query, mcp, showArchive]);

  const excluded = new Set([...(excludeIds ?? []), ...(multi ? value : [])]);
  const visibleResults = results.filter((r) => !excluded.has(r.id));

  function pick(result: ElementSearchResult) {
    onPick?.(result);
    if (multi) {
      if (!value.includes(result.id)) onChange([...value, result.id]);
    } else {
      onChange([result.id]);
    }
    setQuery("");
    setResults([]);
    setOpen(false);
  }

  function removeChip(id: string) {
    onChange(value.filter((v) => v !== id));
  }

  return (
    <div className="edit-search-picker">
      {value.length > 0 && (
        <div className="edit-search-picker-chips">
          {value.map((id) => (
            <span key={id} className="edit-chip" title={titleFor?.(id) || id}>
              <span className="edit-chip-id">{id}</span>
              {titleFor?.(id) && <span className="edit-chip-title">{titleFor(id)}</span>}
              {!disabled && (
                <button
                  type="button"
                  className="edit-chip-remove"
                  onClick={() => removeChip(id)}
                  aria-label={`Remove ${id}`}
                  data-tip="Drop this item from the current selection."
                >
                  ×
                </button>
              )}
            </span>
          ))}
        </div>
      )}
      {!disabled && (!multi ? value.length === 0 : true) && (
        <div className="edit-search-picker-input-wrap">
          <input
        id={inputId}
            type="text"
            className="edit-form-input edit-search-picker-input"
            placeholder={placeholder || "Search elements…"}
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setOpen(true);
            }}
            onFocus={() => setOpen(true)}
            onBlur={() => setTimeout(() => setOpen(false), 150)}
            data-tip="Type to search for an element by id or title, then pick it from the list."
          />
          {open && query.trim().length >= MIN_QUERY_LENGTH && (
            <div className="edit-search-picker-dropdown">
              {loading && <div className="edit-search-picker-empty">Searching…</div>}
              {!loading && visibleResults.length === 0 && (
                <div className="edit-search-picker-empty">No matches</div>
              )}
              {!loading &&
                visibleResults.map((r) => (
                  <button
                    type="button"
                    key={r.id}
                    className="edit-search-picker-option"
                    onMouseDown={(e) => {
                      e.preventDefault(); // survive the input's onBlur
                      pick(r);
                    }}
                  >
                    <span className="edit-search-picker-option-id">{r.id}</span>
                    <span className="edit-search-picker-option-title">{r.title}</span>
                    {r.archived && <span className="edit-search-picker-option-archived">archived</span>}
                  </button>
                ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
