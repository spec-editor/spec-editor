"use client";

/**
 * LineageDialog — WID-062: the full transitive ancestor/descendant chain of
 * an element, opened from the tree (SCR-002) or the detail panel (SCR-007).
 *
 * @implements WID-062
 *
 * The whole chain (both directions, transitive to the leaves, grouped by
 * relationship type) comes back in one `get_lineage` call — no further
 * fetches are needed to expand a branch, since the server already walked
 * it all (`src/storage/lineage.py`). Clicking a node never closes the
 * dialog: it pushes the current root onto `stack` and re-fetches from the
 * clicked node as the new root, and calls `onNavigate` so the caller's tree
 * (`ElementTree`, via its own `selectedId` prop) focuses the same node —
 * the one behavior the requirement allows, no alternative. "{uiText("lineageBack")}" pops
 * `stack`, restoring the previous root the same way. Both live only for
 * this dialog's session (component state, not persisted).
 *
 * Suspect state (`suspect`/`changed_side`/`changed_at`) is FIE-027's own,
 * passed through unchanged by `build_lineage` — this component only
 * decides whether to show WID-063's indicator (`suspect === true`) or
 * nothing (`suspect` `false`/`null`, e.g. a structural edge or a link with
 * no recorded snapshot yet); it computes no suspect semantics of its own,
 * and `suspectTip` (imported from `RelationshipEditor`, WID-063's own
 * tooltip wording) is reused rather than duplicated.
 */
import { useCallback, useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { STATUS_COLORS } from "@/styles/theme";
import { suspectTip } from "@/components/edit/RelationshipEditor";
import { uiText } from "@/config/uiPresentation";

interface LineageApiNode {
  id: string;
  title: string;
  aspect: string;
  status: string;
  suspect?: boolean | null;
  has_snapshot?: boolean | null;
  changed_side?: string | null;
  changed_at?: string | null;
  cycle: boolean;
  groups?: Record<string, LineageApiNode[]>;
}

interface LineageResult {
  root?: { id: string; title: string; aspect: string; status: string };
  up?: Record<string, LineageApiNode[]>;
  down?: Record<string, LineageApiNode[]>;
  error?: string;
}

export interface LineageDialogProps {
  /** The element the dialog was opened for — a fresh invocation (a new
   * `key` from the caller) always starts a new session with an empty
   * back stack, even if it names the same id as a session that was just
   * closed. */
  rootId: string;
  /** Called with a node's id every time the dialog's own root changes
   * (a node click, or "{uiText("lineageBack")}") — the caller's job is only to focus that
   * id in SCR-002, never to close or re-key this dialog. */
  onNavigate: (id: string) => void;
  onClose: () => void;
}

/** @implements WID-063 — a suspect link is only marked; re-verification is
 * the analyst's task, so the row offers no confirm action. */
function NodeRow({
  node,
  onSelect,
}: {
  node: LineageApiNode;
  onSelect: (id: string) => void;
}) {
  const suspect = node.suspect === true && node.has_snapshot !== false;

  return (
    <li className="lineage-node" data-testid="lineage-node" data-element-id={node.id}>
      <button
        type="button"
        className="lineage-node-btn"
        onClick={() => onSelect(node.id)}
        data-tip="Rebuild this dialog from this element as the new root."
      >
        <span
          className="element-dot"
          style={{ background: STATUS_COLORS[node.status] || STATUS_COLORS.draft }}
        />
        <span className="element-id">{node.id}</span>
        <span className="lineage-node-title">{node.title}</span>
        <span className="lineage-node-meta">{node.aspect} · {node.status}</span>
      </button>
      {suspect ? (
        <span
          className="edit-rel-suspect-badge"
          data-spec-id="WID-063"
          data-testid="lineage-suspect-indicator"
          data-tip={suspectTip(node)}
          tabIndex={0}
          role="img"
          aria-label={suspectTip(node)}
        >
          ⚠
        </span>
      ) : null}
      {node.cycle ? (
        <span
          className="lineage-cycle-badge"
          data-testid="lineage-cycle-badge"
          data-tip="This element already appears higher up this same branch — traversal stops here to avoid looping."
        >
          ⟲ cycle
        </span>
      ) : null}
      {node.groups && Object.keys(node.groups).length > 0 && (
        <GroupList groups={node.groups} onSelect={onSelect} />
      )}
    </li>
  );
}

function GroupList({
  groups,
  onSelect,
}: {
  groups: Record<string, LineageApiNode[]>;
  onSelect: (id: string) => void;
}) {
  return (
    <ul className="lineage-group-list">
      {Object.entries(groups).map(([relType, nodes]) => (
        <li key={relType} className="lineage-group">
          <div className="lineage-group-title">
            {relType} <span className="lineage-group-count">({nodes.length})</span>
          </div>
          <ul className="lineage-node-list">
            {nodes.map((node) => (
              <NodeRow key={`${relType}-${node.id}`} node={node} onSelect={onSelect} />
            ))}
          </ul>
        </li>
      ))}
    </ul>
  );
}

function Direction({
  label,
  emptyMessage,
  groups,
  onSelect,
  testId,
}: {
  label: string;
  emptyMessage: string;
  groups: Record<string, LineageApiNode[]> | undefined;
  onSelect: (id: string) => void;
  testId: string;
}) {
  const hasGroups = !!groups && Object.keys(groups).length > 0;
  return (
    <div className="lineage-direction" data-testid={testId}>
      <div className="lineage-direction-title">{label}</div>
      {hasGroups ? (
        <GroupList groups={groups!} onSelect={onSelect} />
      ) : (
        <div className="lineage-empty">{emptyMessage}</div>
      )}
    </div>
  );
}

export function LineageDialog({ rootId, onNavigate, onClose }: LineageDialogProps) {
  const mcp = useMcp();
  const [stack, setStack] = useState<string[]>([]);
  const [currentRoot, setCurrentRoot] = useState(rootId);
  const [data, setData] = useState<LineageResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    mcp
      .callToolJson<LineageResult>("get_lineage", { element_id: currentRoot })
      .then((r) => {
        if (cancelled) return;
        if (r.error) {
          setError(r.error);
          return;
        }
        setData(r);
      })
      .catch((e: any) => {
        if (!cancelled) setError(e.message);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [currentRoot, mcp]);

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  const goTo = useCallback(
    (id: string) => {
      if (id === currentRoot) return;
      setStack((s) => [...s, currentRoot]);
      setCurrentRoot(id);
      onNavigate(id);
    },
    [currentRoot, onNavigate],
  );

  const goBack = useCallback(() => {
    setStack((s) => {
      if (s.length === 0) return s;
      const prev = s[s.length - 1];
      setCurrentRoot(prev);
      onNavigate(prev);
      return s.slice(0, -1);
    });
  }, [onNavigate]);

  return (
    <div className="lineage-overlay" onClick={onClose} role="presentation">
      <div
        className="lineage-dialog"
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-label={uiText("lineageTitle")}
        data-spec-id="WID-062"
      >
        <div className="lineage-header">
          {stack.length > 0 && (
            <button
              type="button"
              className="lineage-back-btn"
              onClick={goBack}
              data-testid="lineage-back-btn"
              data-tip="Restore the previous root of this dialog."
            >
              {uiText("lineageBack")}
            </button>
          )}
          <span className="lineage-title">{uiText("lineageTitle")}</span>
          <button
            type="button"
            className="lineage-close-btn"
            onClick={onClose}
            data-testid="lineage-close-btn"
            data-tip="Close this dialog."
          >
            ✕
          </button>
        </div>

        {loading && <LoadingState message={`Loading lineage for ${currentRoot}...`} />}
        {error && <ErrorBanner message={error} />}

        {!loading && !error && data?.root && (
          <div className="lineage-body">
            <div className="lineage-root" data-testid="lineage-root">
              <span
                className="element-dot"
                style={{ background: STATUS_COLORS[data.root.status] || STATUS_COLORS.draft }}
              />
              <span className="element-id">{data.root.id}</span>
              <span className="lineage-node-title">{data.root.title}</span>
              <span className="lineage-node-meta">
                {data.root.aspect} · {data.root.status}
              </span>
            </div>

            <Direction
              label={uiText("lineageUp")}
              emptyMessage={uiText("lineageNoAncestors")}
              groups={data.up}
              onSelect={goTo}
              testId="lineage-up"
            />
            <Direction
              label={uiText("lineageDown")}
              emptyMessage={uiText("lineageNoDescendants")}
              groups={data.down}
              onSelect={goTo}
              testId="lineage-down"
            />
          </div>
        )}
      </div>
    </div>
  );
}
