"use client";

/**
 * EditToolbar — task 9.6's toolbar for creating an element, from the web
 * UI. Exported for the coordinator to mount in `pages/index.tsx` (this
 * task does not touch that file) — typically in the top `.toolbar` row,
 * alongside the aspect chips.
 *
 * @implements WID-058 — this toolbar does NOT run validation. That used to
 * live here as a second "Validate" button/call site; it was removed so the
 * validate tool has exactly one caller: the "Validate" button inside
 * `ValidationPanel` (SCR-008) itself, on the design × text dashboard.
 *
 * @implements WID-057 — this toolbar used to also carry an "Export"
 * button that called `export_srs` and downloaded its response. Removed
 * entirely (not disabled, not hidden-behind-a-flag): `export_srs`'s
 * JSON-RPC response has no `path` field in practice and its `content` is
 * only a truncated preview (first 20 elements per section, 500 chars
 * each), so the button's own download never matched what it claimed to
 * hand the user — the kind of control WID-057 requires be absent rather
 * than dressed up with a caveat. The server still writes the full SRS to
 * `<project_path>/srs.md` on every `export_srs` call for anything that
 * needs the file; there is currently no UI control that triggers it.
 *
 * ── Props contract ──────────────────────────────────────────────────────
 *   - `defaultAspect?: string` — preselects the aspect in the "＋ New
 *     element" modal's `ElementForm` (e.g. the page's current
 *     `diagramAspect`). Omit to let the methodology's first aspect win.
 *   - `onCreated(id: string): void` — called once, after `write_element`
 *     succeeds and the modal has closed. The host page should use this to
 *     refresh whatever else shows elements (tree, diagram) and typically
 *     navigate to the new element (`setSelectedElementId(id)` +
 *     `setShowDetail(true)` in `pages/index.tsx`'s current shape). Not
 *     called on a validation/server error — the modal stays open with the
 *     error shown inline instead.
 *
 * ── Visibility ──────────────────────────────────────────────────────────
 * @implements WID-057 — the whole toolbar (there is nothing else in it) is
 * omitted, not disabled, when `write_element` isn't in `listTools()` —
 * via the shared `useControlVisibility` guard, the same one `ElementDetail`
 * uses for its own Edit/New sibling/Delete controls.
 */
import { useState } from "react";
import { useControlVisibility } from "@/mcp/useControlVisibility";
import { ElementForm } from "@/components/edit/ElementForm";
import { AccessibleModal } from "@/components/ui/AccessibleModal";

export interface EditToolbarProps {
  defaultAspect?: string;
  onCreated: (id: string) => void;
  className?: string;
}

// @implements WID-023
export function EditToolbar({ defaultAspect, onCreated, className }: EditToolbarProps) {
  const canWrite = useControlVisibility("write_element");
  const [showCreate, setShowCreate] = useState(false);

  if (canWrite !== true) return null;

  return (
    <div className={`edit-toolbar ${className || ""}`}>
      <button
        type="button"
        className="edit-toolbar-btn"
        data-tip="Open a form to create a new element in the current aspect."
        // @implements WID-023 -- the trigger is disabled while its dialog is open (SRC-BUG-977, s87).
        disabled={showCreate}
        onClick={() => setShowCreate(true)}
      >
        ＋ New element
      </button>

      {showCreate && (
        <AccessibleModal labelledBy="new-element-title" onDismiss={() => setShowCreate(false)}>
            <div className="edit-modal-header">
              <span id="new-element-title" className="edit-modal-title">New element</span>
              <button
                type="button"
                className="edit-modal-close"
                aria-label="Close"
                data-tip="Discard this new element and dismiss the form."
                onClick={() => setShowCreate(false)}
              >
                ✕
              </button>
            </div>
            <div className="edit-modal-body">
              <ElementForm
                mode="create"
                defaultAspect={defaultAspect}
                onSaved={(id) => {
                  setShowCreate(false);
                  onCreated(id);
                }}
                onCancel={() => setShowCreate(false)}
              />
            </div>
        </AccessibleModal>
      )}
    </div>
  );
}
