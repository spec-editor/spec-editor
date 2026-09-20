"use client";
import { useCallback, useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { LoadingState, ErrorBanner, EmptyState } from "@/components/ui";
import { STATUS_COLORS } from "@/styles/theme";
import { ElementForm } from "@/components/edit/ElementForm";
import { RelationshipEditor } from "@/components/edit/RelationshipEditor";
import { ConfirmDialog } from "@/components/edit/ConfirmDialog";
import { useDetailSections } from "@/shell/registry";
import type {
  EditableElementData,
  MethodologyResult,
  RelationshipsByType,
  WriteToolResult,
} from "@/edit/types";

interface SpecElement {
  id: string;
  title: string;
  aspect?: string;
  element_type?: string;
}
interface Link {
  id: string;
  title: string;
}
/** `read_element`'s real shape (confirmed against a running server) —
 * `relationships` is a dict keyed by relationship-type name, each value a
 * list of `{role, target}` entries. See `src/edit/types.ts`'s
 * `RelationshipsByType` doc comment: this used to be assumed a flat array
 * (`Array.isArray(el.relationships)`, always false for this shape), so the
 * "Relationships" section silently rendered nothing against a real
 * server — fixed here as part of task 9.6 alongside adding the editor. */
type ElementData = EditableElementData;

export interface ElementDetailProps {
  elementId: string;
  onNavigate?: (id: string) => void;
  /**
   * Called after a successful edit-save, "＋ New sibling" create, or
   * delete — lets the host page refresh whatever else shows this element
   * (tree, diagram, breadcrumbs). Not called on a validation/server error
   * (the relevant form/dialog stays open with the error shown inline
   * instead).
   *
   * - `"updated"` / `"created"`: `id` is the element that was saved
   *   (for `"created"`, the *new* sibling's id, not `elementId`).
   * - `"deleted"`: `id` is `elementId` itself — this panel then shows its
   *   own "deleted" placeholder rather than trying to re-`read_element` it.
   */
  onChanged?: (id: string, action: "created" | "updated" | "deleted") => void;
  className?: string;
}

/** Truncate long titles for display. */
function truncate(s: string, max: number): string {
  return s.length <= max ? s : s.slice(0, max - 1) + "…";
}

export function ElementDetail({ elementId, onNavigate, onChanged, className }: ElementDetailProps) {
  const mcp = useMcp();
  // Phase 11.3a: Pro's own Element Detail extras (Code, Gates, Diff/
  // versions' code parts) — none today (the OSS `ElementDetail` never had
  // a Code/Gates/version-history section for Pro to extend; every real
  // `DiffPanel`/`VersionModal` usage was already inside a Pro-owned view —
  // see `shell/registry.ts`'s `registerDetailSection`). Reading this live
  // (rather than a plain getter) means a Pro bundle that registers one
  // after this panel already mounted still shows up without a reload.
  const extraSections = useDetailSections();
  const [el, setEl] = useState<ElementData | null>(null);
  const [titleById, setTitleById] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [deleted, setDeleted] = useState(false);

  // ── Editing affordances — hidden entirely when the server is read-only ──
  const [canWrite, setCanWrite] = useState(false);
  const [methodology, setMethodology] = useState<MethodologyResult | null>(null);
  const [mode, setMode] = useState<"view" | "edit" | "new-sibling">("view");
  const [deleteStep, setDeleteStep] = useState<"closed" | "confirm" | "confirm-force">("closed");
  const [deleting, setDeleting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [r, all] = await Promise.all([
        mcp.callToolJson<ElementData>("read_element", { element_id: elementId }),
        mcp.callToolJson<{ elements: SpecElement[] }>("list_all_elements", {}),
      ]);
      setEl(r);
      const lookup: Record<string, string> = {};
      for (const e of all.elements || []) {
        lookup[e.id] = e.title || e.id;
      }
      setTitleById(lookup);
    } catch (e: any) {
      setError(e.message);
      setLoading(false);
      return;
    }
    try {
      const tools = await mcp.listTools();
      setCanWrite(tools.some((t) => t.name === "write_element"));
    } catch {
      setCanWrite(false);
    }
    setLoading(false);
  }, [elementId, mcp]);

  useEffect(() => {
    let cancelled = false;
    setDeleted(false);
    setMode("view");
    setDeleteStep("closed");
    setActionError(null);
    (async () => {
      await load();
      if (cancelled) return;
    })();
    return () => {
      cancelled = true;
    };
  }, [elementId, load]);

  // Methodology is only needed once editing UI is actually shown — fetched
  // lazily rather than on every ElementDetail mount.
  useEffect(() => {
    if (!canWrite || methodology) return;
    let cancelled = false;
    mcp
      .callToolJson<MethodologyResult>("get_methodology", {})
      .then((m) => {
        if (!cancelled) setMethodology(m);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [canWrite, methodology, mcp]);

  const titleFor = useCallback((id: string) => titleById[id], [titleById]);

  function resolve(id: string): Link {
    return { id, title: titleById[id] || id };
  }

  function handleSaved(_id: string) {
    setMode("view");
    onChanged?.(elementId, "updated");
    load();
  }

  function handleSiblingSaved(newId: string) {
    setMode("view");
    onChanged?.(newId, "created");
    onNavigate?.(newId);
  }

  function requestDelete() {
    setDeleteStep("confirm");
  }

  function runDelete(force: boolean) {
    if (!el) return;
    setDeleting(true);
    setActionError(null);
    mcp
      .callToolJson<WriteToolResult>("delete_element", { element_id: el.id, force })
      .then((r) => {
        if (r.status === "error") {
          // SRC-* protection without force: offer the force step instead
          // of just failing silently.
          if (!force && /protected/i.test(r.message || "")) {
            setDeleteStep("confirm-force");
            return;
          }
          setActionError(r.message || "delete_element failed");
          setDeleteStep("closed");
          return;
        }
        setDeleteStep("closed");
        setDeleted(true);
        onChanged?.(el.id, "deleted");
      })
      .catch((e: unknown) => {
        setActionError(e instanceof Error ? e.message : "delete_element failed");
        setDeleteStep("closed");
      })
      .finally(() => setDeleting(false));
  }

  if (loading) return <LoadingState message={`Loading ${elementId}...`} />;
  if (error) return <ErrorBanner message={error} />;

  if (deleted) {
    return (
      <div className={`panel panel-padded ${className || ""}`}>
        <EmptyState message={`Element ${elementId} deleted.`} />
      </div>
    );
  }

  if (!el) return null;

  const relationships: RelationshipsByType = el.relationships || {};
  const parentId = el.parent || undefined;

  return (
    <div
      className={`panel panel-padded ${className || ""}`}
      style={{ overflow: "auto", maxHeight: "100%" }}
    >
      <div className="detail-header">
        <div className="detail-header-row">
          <span className="detail-id">{el.id}</span>
          <span
            className="detail-status"
            style={{ color: STATUS_COLORS[el.status] || "#888" }}
          >
            {el.status}
          </span>
          {canWrite && mode === "view" && (
            <div className="edit-detail-actions">
              <button
                type="button"
                className="edit-toolbar-btn"
                onClick={() => setMode("edit")}
                data-testid="edit-detail-edit-btn"
                data-tip="Turn this read-only detail into an editable form."
              >
                Edit
              </button>
              <button
                type="button"
                className="edit-toolbar-btn"
                onClick={() => setMode("new-sibling")}
                data-testid="edit-detail-new-sibling-btn"
                data-tip="Create a new element with the same parent and aspect as this one."
              >
                ＋ New sibling
              </button>
              <button
                type="button"
                className="edit-toolbar-btn edit-toolbar-btn--danger"
                onClick={requestDelete}
                data-testid="edit-detail-delete-btn"
                data-tip="Permanently remove this element, after confirming."
              >
                Delete
              </button>
            </div>
          )}
        </div>
        <h2 className="detail-title">{el.title}</h2>
        <div className="detail-meta">
          <span className="detail-meta-item">
            📂 {el.aspect} / {el.element_type}
          </span>
          {el.tags?.length ? (
            <span className="detail-meta-item">🏷️ {el.tags.join(", ")}</span>
          ) : null}
        </div>
        {actionError && <div className="edit-form-error-banner">⚠️ {actionError}</div>}
      </div>

      {mode === "edit" && (
        <ElementForm
          mode="edit"
          initialValues={el}
          onSaved={handleSaved}
          onCancel={() => setMode("view")}
        />
      )}

      {mode === "new-sibling" && (
        <ElementForm
          mode="create"
          defaultAspect={el.aspect}
          defaultElementType={el.element_type}
          onSaved={handleSiblingSaved}
          onCancel={() => setMode("view")}
        />
      )}

      {mode === "view" && (
        <>
          {el.content && (
            <div className="detail-section">
              <h3 className="detail-section-title">Description</h3>
              <div className="detail-content">{el.content}</div>
            </div>
          )}
          {parentId && (
            <LinkSection
              title="Parent"
              links={[resolve(parentId)]}
              onNavigate={onNavigate}
            />
          )}
          {el.children && el.children.length > 0 && (
            <LinkSection
              title={`Children (${el.children.length})`}
              links={el.children.map(resolve)}
              onNavigate={onNavigate}
            />
          )}

          <div className="detail-section">
            <h3 className="detail-section-title">
              Relationships ({Object.values(relationships).reduce((n, l) => n + l.length, 0)})
            </h3>
            <RelationshipEditor
              elementId={el.id}
              aspect={el.aspect}
              relationships={relationships}
              titleFor={titleFor}
              methodology={methodology}
              editable={canWrite}
              onNavigate={onNavigate}
              onChanged={load}
            />
          </div>

          {el.derived_from?.length ? (
            <LinkSection
              title="Derived From"
              links={el.derived_from.map(resolve)}
              onNavigate={onNavigate}
              prefix="📄"
            />
          ) : null}

          {extraSections.map(({ id, component: ExtraSection }) => (
            <ExtraSection key={id} elementId={el.id} onNavigate={onNavigate} />
          ))}
        </>
      )}

      {deleteStep === "confirm" && el.id.startsWith("SRC-") && (
        <ConfirmDialog
          title="SRC-* elements are protected"
          message={
            <>
              <p>
                <code>{el.id}</code> is a source requirement — these are protected from
                deletion by default, to avoid accidentally losing traceability.
              </p>
              <p>Continue to force-delete anyway?</p>
            </>
          }
          confirmLabel="Continue"
          busy={deleting}
          onCancel={() => setDeleteStep("closed")}
          onConfirm={() => setDeleteStep("confirm-force")}
        />
      )}
      {deleteStep === "confirm" && !el.id.startsWith("SRC-") && (
        <ConfirmDialog
          title="Delete element"
          message={<>Delete <code>{el.id}</code>? This cannot be undone.</>}
          confirmLabel="Delete"
          danger
          busy={deleting}
          onCancel={() => setDeleteStep("closed")}
          onConfirm={() => runDelete(false)}
        />
      )}
      {deleteStep === "confirm-force" && (
        <ConfirmDialog
          title="Force-delete a protected element"
          message={
            <>
              This bypasses SRC-* protection for <code>{el.id}</code>. This cannot be undone.
            </>
          }
          confirmLabel="Force delete"
          danger
          busy={deleting}
          onCancel={() => setDeleteStep("closed")}
          onConfirm={() => runDelete(true)}
        />
      )}
    </div>
  );
}

function LinkSection({
  title,
  links,
  onNavigate,
  prefix = "📎",
}: {
  title: string;
  links: Link[];
  onNavigate?: (id: string) => void;
  prefix?: string;
}) {
  return (
    <div className="detail-section">
      <h3 className="detail-section-title">{title}</h3>
      <div className="detail-link-list">
        {links.map((link) => (
          <button
            key={link.id}
            className="detail-link"
            onClick={() => onNavigate?.(link.id)}
            title={link.title}
          >
            {prefix} <span className="rel-target-id">{link.id}</span>
            <span className="rel-target-title">
              {truncate(link.title, 50)}
            </span>
          </button>
        ))}
      </div>
    </div>
  );
}
