"use client";

/**
 * RelationshipEditor — the relationships section of `ElementDetail` (task
 * 9.6): existing relationships grouped by type with a "×" to remove
 * (confirmed via `ConfirmDialog`, then `remove_relationship`), and a "＋
 * Add relationship" inline form (type filtered by `relationshipTypesFor`,
 * target via `SearchPicker`, optional role) via `add_relationship`. Calls
 * `onChanged()` after either succeeds so `ElementDetail` re-fetches the
 * element (this component holds no relationship state of its own beyond
 * the pending remove/add UI — `relationships` is owned by the caller).
 *
 * `read_element`'s real `relationships` shape is a dict keyed by
 * relationship-type name, each value a list of `{role, target}` entries —
 * confirmed against a running server (`src/edit/types.ts`'s
 * `RelationshipsByType`) — **not** a flat array. `ElementDetail` used to
 * assume a flat array (`Array.isArray(el.relationships)`), which is always
 * false for this shape, so every relationship silently failed to render;
 * this component (and `ElementDetail`'s fix, in the same task) is the
 * correction.
 *
 * `editable` hides the "×"/"Add relationship" controls (but never the
 * read-only list itself) when the server has no `write_element` tool —
 * `ElementDetail` passes this through from its own `listTools()` check.
 *
 * ── WID-063 (suspect-link chip) ─────────────────────────────────────────
 * Each entry's `suspect`/`changed_side`/`changed_at` (FIE-027, computed
 * server-side — never recomputed here) colour the relationship chip with
 * the attention token and a hover hint naming the changed side and date.
 * There are no confirm controls: re-verification is the analyst's task.
 */
import { useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { ConfirmDialog } from "@/components/edit/ConfirmDialog";
import { SearchPicker } from "@/components/edit/SearchPicker";
import { relationshipTypesFor } from "@/edit/model";
import type { MethodologyResult, RelationshipsByType, WriteToolResult } from "@/edit/types";
import { formatWhen } from "@/views/board/DeliveryColumns";

/** @implements WID-063 — the one place the "changed side + date" tooltip
 * wording is built, so every consumer (this editor's own rows, and
 * `LineageDialog`'s nodes — WID-062) reads identically. */
export function suspectTip(entry: { changed_side?: string | null; changed_at?: string | null }): string {
  const side =
    entry.changed_side === "both"
      ? "both sides"
      : entry.changed_side === "source"
        ? "the source"
        : "the target";
  const when = entry.changed_at ? ` on ${formatWhen(entry.changed_at)}` : "";
  return `Suspect link: ${side} changed since this link was confirmed${when}.`;
}

export interface RelationshipEditorProps {
  elementId: string;
  /** The element's own aspect — relationship types offered in "＋ Add
   * relationship" are filtered to those declared with this as a source
   * aspect. */
  aspect: string;
  relationships: RelationshipsByType;
  /** Best-effort id -> title lookup for display (e.g. `ElementDetail`'s
   * own `titleById`). Falls back to the bare id when unknown. */
  titleFor: (id: string) => string | undefined;
  methodology: MethodologyResult | null;
  editable: boolean;
  onNavigate?: (id: string) => void;
  onChanged: () => void;
  className?: string;
}

export function RelationshipEditor({
  elementId,
  aspect,
  relationships,
  titleFor,
  methodology,
  editable,
  onNavigate,
  onChanged,
  className,
}: RelationshipEditorProps) {
  const mcp = useMcp();
  const [pendingRemove, setPendingRemove] = useState<{ relType: string; target: string } | null>(null);
  const [removing, setRemoving] = useState(false);
  const [removeError, setRemoveError] = useState<string | null>(null);

  const [adding, setAdding] = useState(false);
  const [newRelType, setNewRelType] = useState("");
  const [newTarget, setNewTarget] = useState<string[]>([]);
  const [newRole, setNewRole] = useState("");
  const [savingAdd, setSavingAdd] = useState(false);
  const [addError, setAddError] = useState<string | null>(null);

  const relTypes = relationshipTypesFor(methodology, aspect);

  useEffect(() => {
    if (relTypes.length === 0) return;
    if (!relTypes.some((rt) => rt.name === newRelType)) setNewRelType(relTypes[0].name);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [relTypes.map((rt) => rt.name).join(",")]);

  // @implements REQ-217 -- every recorded link is listed, none filtered out.
  const groups = Object.entries(relationships)
    .map(([relType, entries]) => [relType, entries] as const)
    .filter(([, entries]) => entries.length > 0)
    .sort(([a], [b]) => a.localeCompare(b));

  const isSuspect = (entry: RelationshipsByType[string][number]) => !!entry.suspect;

  function resetAddForm() {
    setAdding(false);
    setNewTarget([]);
    setNewRole("");
    setAddError(null);
  }

  function handleAdd() {
    const target = newTarget[0];
    if (!target || !newRelType) return;
    setSavingAdd(true);
    setAddError(null);
    mcp
      .callToolJson<WriteToolResult>("add_relationship", {
        source_id: elementId,
        rel_type: newRelType,
        target_id: target,
        ...(newRole.trim() ? { role: newRole.trim() } : {}),
      })
      .then((r) => {
        if (r.status === "error") {
          setAddError(r.message || "add_relationship failed");
          return;
        }
        resetAddForm();
        onChanged();
      })
      .catch((e: unknown) => setAddError(e instanceof Error ? e.message : "add_relationship failed"))
      .finally(() => setSavingAdd(false));
  }

  function handleConfirmRemove() {
    if (!pendingRemove) return;
    setRemoving(true);
    setRemoveError(null);
    mcp
      .callToolJson<WriteToolResult>("remove_relationship", {
        source_id: elementId,
        rel_type: pendingRemove.relType,
        target_id: pendingRemove.target,
      })
      .then((r) => {
        setPendingRemove(null);
        if (r.status === "error") {
          setRemoveError(r.message || "remove_relationship failed");
          return;
        }
        onChanged();
      })
      .catch((e: unknown) => {
        setPendingRemove(null);
        setRemoveError(e instanceof Error ? e.message : "remove_relationship failed");
      })
      .finally(() => setRemoving(false));
  }

  return (
    <div className={`edit-rel-editor ${className || ""}`} data-testid="edit-rel-editor">
      {groups.length === 0 && <p className="edit-rel-empty">No relationships.</p>}

      {groups.map(([relType, entries]) => (
        <div key={relType} className="edit-rel-group">
          <div className="edit-rel-group-title">
            {relType} <span className="edit-rel-group-count">({entries.length})</span>
          </div>
          {entries.map((entry, i) => {
            const suspect = isSuspect(entry);
            return (
              <div key={`${relType}-${entry.target}-${i}`} className="edit-rel-row" data-testid="edit-rel-row">
                <button
                  type="button"
                  className={`detail-link edit-rel-target${suspect ? " edit-rel-target--attention" : ""}`}
                  data-spec-id={suspect ? "WID-063" : undefined}
                  data-testid={suspect ? "edit-rel-suspect-chip" : undefined}
                  onClick={() => onNavigate?.(entry.target)}
                  title={suspect ? suspectTip(entry) : titleFor(entry.target) || entry.target}
                >
                  <span className="rel-role">{entry.role}</span>
                  <span className="rel-arrow"> → </span>
                  <span className="rel-target-id">{entry.target}</span>
                  <span className="rel-target-title">{titleFor(entry.target) || entry.target}</span>
                  {entry.state === "fix_verified" && (
                    <span className="rel-resolved" data-testid="edit-rel-resolved-mark"> (fix verified)</span>
                  )}
                </button>
                {editable && (
                  <button
                    type="button"
                    className="edit-rel-remove"
                    aria-label={`Remove relationship ${relType} -> ${entry.target}`}
                    data-testid="edit-rel-remove-btn"
                    data-tip="Detach this relationship, after confirming."
                    onClick={() => setPendingRemove({ relType, target: entry.target })}
                  >
                    ×
                  </button>
                )}
              </div>
            );
          })}
        </div>
      ))}

      {editable && !adding && (
        <button
          type="button"
          className="edit-rel-add-btn"
          data-testid="edit-rel-add-btn"
          data-tip="Link this element to another one you choose."
          onClick={() => setAdding(true)}
        >
          ＋ Add relationship
        </button>
      )}

      {editable && adding && (
        <div className="edit-rel-add-form" data-testid="edit-rel-add-form">
          <select
            className="edit-form-select"
            value={newRelType}
            data-testid="edit-rel-type-select"
            data-tip="Choose the type of relationship to add."
            onChange={(e) => setNewRelType(e.target.value)}
          >
            {relTypes.length === 0 && <option value="">No relationship types for this aspect</option>}
            {relTypes.map((rt) => (
              <option key={rt.name} value={rt.name}>
                {rt.title || rt.name}
              </option>
            ))}
          </select>
          <SearchPicker
            multi={false}
            value={newTarget}
            excludeIds={[elementId]}
            placeholder="Search target element…"
            titleFor={titleFor}
            onChange={setNewTarget}
          />
          <input
            type="text"
            className="edit-form-input"
            placeholder="role (optional)"
            value={newRole}
            onChange={(e) => setNewRole(e.target.value)}
            data-tip="Optional role label describing this relationship (e.g. 'implements')."
          />
          {addError && <div className="edit-form-error">{addError}</div>}
          <div className="edit-rel-add-actions">
            <button
              type="button"
              className="edit-toolbar-btn"
              onClick={resetAddForm}
              disabled={savingAdd}
              data-tip="Discard this relationship and close the form."
            >
              Cancel
            </button>
            <button
              type="button"
              className="edit-toolbar-btn edit-toolbar-btn--primary"
              disabled={savingAdd || !newTarget[0] || !newRelType}
              data-testid="edit-rel-add-confirm"
              onClick={handleAdd}
              data-tip="Save this new relationship."
            >
              {savingAdd ? "Adding…" : "Add"}
            </button>
          </div>
        </div>
      )}

      {removeError && <div className="edit-form-error-banner">⚠️ {removeError}</div>}

      {pendingRemove && (
        <ConfirmDialog
          title="Remove relationship"
          message={
            <>
              Remove <code>{pendingRemove.relType}</code> → <code>{pendingRemove.target}</code>?
            </>
          }
          confirmLabel="Remove"
          danger
          busy={removing}
          onCancel={() => setPendingRemove(null)}
          onConfirm={handleConfirmRemove}
        />
      )}

    </div>
  );
}
