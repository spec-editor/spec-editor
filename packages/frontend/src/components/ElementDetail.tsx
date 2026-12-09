"use client";
import { memo, useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { TracedMark, useTracedElementIds } from "@/mcp/tracedElements";
import { invalidateElementList } from "@/mcp/elementList";
import { useControlVisibility } from "@/mcp/useControlVisibility";
import { LoadingState, EmptyState } from "@/components/ui";
import { ElementForm } from "@/components/edit/ElementForm";
import { ConfirmDialog } from "@/components/edit/ConfirmDialog";
import { DemoRecordPanel } from "@/components/DemoRecordPanel";
import { ManualExportDialog } from "@/components/edit/ManualExportDialog";
import { ElementDesignText, type CardMenuItem, type CardPlacement } from "@/views/element/ElementDesignText";
import type { EditableElementData, WriteToolResult } from "@/edit/types";
import { uiText } from "@/config/uiPresentation";

import { CardPriorityPanel } from "@/views/board/CardPriorityPanel";
import { PathTab, onPathTabRequest, pathTabRequested } from "@/views/board/PathTab";

type ElementData = EditableElementData;

export interface ElementDetailProps {
  elementId: string;
  onNavigate?: (id: string) => void;
  /**
   * Called after a successful edit-save, "New sibling" create, or
   * delete — lets the host page refresh whatever else shows this element
   * (tree, diagram, breadcrumbs). Not called on a validation/server error
   * (the relevant form/dialog stays open with the error shown inline
   * instead).
   *
   * - `"updated"` / `"created"`: `id` is the element that was saved
   *   (for `"created"`, the *new* sibling's id, not `elementId`).
   * - `"deleted"`: `id` is `elementId` itself — this panel then shows its
   *   own "deleted" placeholder rather than trying to re-read it.
   */
  onChanged?: (id: string, action: "created" | "updated" | "deleted") => void;
  /** WID-062: opens the Element Lineage Dialog rooted at this panel's
   * element — this panel's own entry point (the other is `ElementTree`'s
   * per-row action). Omitting it leaves Lineage out of the overflow menu. */
  onOpenLineage?: (id: string) => void;
  /** Where the card is shown: the main column, the right panel (default)
   * or the Delivery inspector. */
  placement?: CardPlacement;
  /** Observation window of the card's delivery facts. */
  window?: string;
  /** `Esc` closes the right-panel instance. */
  onClose?: () => void;
  className?: string;
}

/**
 * The element card with its editing: the one component that shows an element
 * in the Design × Text main column, the right panel and the Delivery
 * inspector. The card itself is `ElementDesignText`; this adds Edit, New
 * sibling, Lineage and Delete behind the header's overflow menu.
 *
 * @implements STE-026
 * @implements WID-115
 * @implements CON-094 — overflow menu entries and the `E` key
 * @implements CON-214 — live signals and per-state live coverage through ElementDesignText
 */
// COM-515: page-wide tree updates must not redraw an unrelated element card.
export const ElementDetail = memo(function ElementDetail({
  elementId,
  onNavigate,
  onChanged,
  onOpenLineage,
  placement = "panel",
  window: viewWindow,
  onClose,
  className,
}: ElementDetailProps) {
  const mcp = useMcp();
  const traced = useTracedElementIds().has(elementId);
  const [deleted, setDeleted] = useState(false);
  // WID-143: a Board card's Path link opens the inspector on the Path tab.
  const [inspectorTab, setInspectorTab] = useState<"details" | "path">(() => (pathTabRequested(elementId) ? "path" : "details"));
  useEffect(() => onPathTabRequest(elementId, () => setInspectorTab("path")), [elementId]);

  // ── Editing affordances — hidden entirely when the server is read-only ──
  // (WID-057's shared guard; `EditToolbar` gates its own "＋ New element"
  // button the same way.)
  const canWrite = useControlVisibility("write_element") === true;
  const [mode, setMode] = useState<"view" | "edit" | "new-sibling">("view");
  const [el, setEl] = useState<ElementData | null>(null);
  const [deleteStep, setDeleteStep] = useState<"closed" | "confirm">("closed");
  const [deleting, setDeleting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  // WID-118: «Export → User manual» is offered on a detailed scenario or a section.
  const [elementType, setElementType] = useState<string | null>(null);
  const [humanAuthored, setHumanAuthored] = useState(false);
  const [manualOpen, setManualOpen] = useState(false);

  // CON-094: `E` opens Edit (ignored while typing in a field). With the
  // main-column card on the page, only that instance answers the key.
  useEffect(() => {
    if (!canWrite || mode !== "view") return;
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (t && (/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable)) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      if (placement !== "main" && document.querySelector('[data-element-card="main"]')) return;
      if (e.key === "e" || e.key === "E") setMode("edit");
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [canWrite, mode, placement]);

  useEffect(() => {
    setDeleted(false);
    setMode("view");
    setDeleteStep("closed");
    setActionError(null);
  }, [elementId]);

  useEffect(() => {
    let cancelled = false;
    setElementType(null);
    setHumanAuthored(false);
    mcp
      .callToolJson<{ element_type?: string; attributes?: { author_kind?: string } }>("read_element", { element_id: elementId })
      .then((r) => {
        if (cancelled) return;
        setElementType(r.element_type ?? null);
        setHumanAuthored(r.attributes?.author_kind === "human");
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [elementId, mcp]);

  // The forms edit the element as `read_element` gives it — read when one opens.
  useEffect(() => {
    if (mode === "view") return;
    let cancelled = false;
    setEl(null);
    mcp
      .callToolJson<ElementData>("read_element", { element_id: elementId })
      .then((r) => {
        if (!cancelled) setEl(r);
      })
      .catch((e: unknown) => {
        if (cancelled) return;
        setActionError(e instanceof Error ? e.message : "read_element failed");
        setMode("view");
      });
    return () => {
      cancelled = true;
    };
  }, [mode, elementId, mcp]);

  function handleSaved(_id: string) {
    setMode("view");
    onChanged?.(elementId, "updated");
  }

  function handleSiblingSaved(newId: string) {
    setMode("view");
    onChanged?.(newId, "created");
    onNavigate?.(newId);
  }

  // @implements COM-1849 -- force carries the human's dialog confirmation.
  // @implements MOD-003.ui_delete_source
  function runDelete() {
    setDeleting(true);
    setActionError(null);
    mcp
      .callToolJson<{ project_key: string; project_path: string }>("get_project_info", {})
      .then(({ project_key, project_path }) => {
        if (!project_key || !project_path) {
          throw new Error("The server did not identify the project for deletion");
        }
        return mcp.callToolJson<WriteToolResult>("delete_element", {
          element_id: elementId,
          force: true,
          project_key,
          project_path,
        });
      })
      .then((r) => {
        if (r.status !== "ok") {
          setActionError(r.message || "delete_element failed");
          setDeleteStep("closed");
          return;
        }
        // The shared list (REQ-038) no longer matches the model.
        invalidateElementList();
        setDeleteStep("closed");
        setDeleted(true);
        onChanged?.(elementId, "deleted");
      })
      .catch((e: unknown) => {
        setActionError(e instanceof Error ? e.message : "delete_element failed");
        setDeleteStep("closed");
      })
      .finally(() => setDeleting(false));
  }

  const rootClass = `element-card ${placement === "main" ? "" : "panel panel-padded "}${className || ""}`;

  if (deleted) {
    return (
      <div className={rootClass} data-spec-id="WID-115">
        <EmptyState message={`Element ${elementId} deleted.`} />
      </div>
    );
  }

  // CON-094: Edit, New sibling, Lineage and Delete live in the overflow menu only.
  const menu: CardMenuItem[] = [
    ...(canWrite
      ? [
          { id: "edit", label: uiText("cardMenuEdit"), testid: "edit-detail-edit-btn", onSelect: () => setMode("edit") },
          { id: "new-sibling", label: uiText("cardMenuNewSibling"), testid: "edit-detail-new-sibling-btn", onSelect: () => setMode("new-sibling") },
        ]
      : []),
    ...(onOpenLineage
      ? [{ id: "lineage", label: uiText("cardMenuLineage"), testid: "edit-detail-lineage-btn", specId: "WID-062", onSelect: () => onOpenLineage(elementId) }]
      : []),
    ...(elementType === "detailed_scenario" || elementType === "section"
      ? [{ id: "export-manual", label: "Export → User manual", testid: "edit-detail-export-manual-btn", specId: "WID-118", onSelect: () => setManualOpen(true) }]
      : []),
    ...(canWrite
      ? [{ id: "delete", label: uiText("cardMenuDelete"), testid: "edit-detail-delete-btn", danger: true, onSelect: () => setDeleteStep("confirm") }]
      : []),
  ];

  return (
    <div className={rootClass} data-spec-id="WID-115">
      {traced && <TracedMark testId="card-traced-mark" />}
      {humanAuthored && <span className="human-mark" data-testid="card-human-mark" title="Added by a human">human</span>}
      {actionError && <div className="edit-form-error-banner" role="alert">{actionError}</div>}

      {mode === "view" && placement === "inspector" && (
        <div role="tablist" aria-label="Inspector tabs" data-testid="inspector-tabs" style={{ display: "flex", gap: 4 }}>
          {(["details", "path"] as const).map((t) => (
            <button key={t} type="button" role="tab" aria-selected={inspectorTab === t} className={`toolbar-btn${inspectorTab === t ? " active" : ""}`} data-testid={`inspector-tab-${t}`} onClick={() => setInspectorTab(t)}>
              {t === "details" ? "Details" : "Path"}
            </button>
          ))}
        </div>
      )}

      {mode === "view" && placement === "inspector" && inspectorTab === "path" && (
        <PathTab elementId={elementId} window={viewWindow} onNavigate={onNavigate} />
      )}

      {mode === "view" && !(placement === "inspector" && inspectorTab === "path") && (
        <ElementDesignText
          elementId={elementId}
          window={viewWindow}
          placement={placement}
          onNavigate={onNavigate}
          menu={menu}
          onClose={onClose}
        />
      )}

      {mode === "view" && placement === "inspector" && inspectorTab === "details" && (
        <CardPriorityPanel elementId={elementId} window={viewWindow} />
      )}

      {mode === "view" && elementType === "detailed_scenario" && <DemoRecordPanel elementId={elementId} />}

      {mode !== "view" && !el && (
        <LoadingState message={`Loading ${elementId}...`} source={`read_element(${elementId})`} />
      )}

      {mode === "edit" && el && (
        <ElementForm
          mode="edit"
          initialValues={el}
          onSaved={handleSaved}
          onCancel={() => setMode("view")}
        />
      )}

      {mode === "new-sibling" && el && (
        <ElementForm
          mode="create"
          defaultAspect={el.aspect}
          defaultElementType={el.element_type}
          onSaved={handleSiblingSaved}
          onCancel={() => setMode("view")}
        />
      )}

      {manualOpen && <ManualExportDialog scope={elementId} onClose={() => setManualOpen(false)} />}
      {deleteStep === "confirm" && (
        <ConfirmDialog
          title="Delete element"
          message={<>Delete <code>{elementId}</code>? This cannot be undone.</>}
          confirmLabel="Delete"
          danger
          busy={deleting}
          onCancel={() => setDeleteStep("closed")}
          onConfirm={runDelete}
        />
      )}
    </div>
  );
});
