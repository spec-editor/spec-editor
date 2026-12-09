"use client";

/**
 * GraphInspector — right-hand panel for the node selected on the graph
 * canvas: a health badge + human-readable reason, incoming/outgoing edges
 * grouped by relationship type, and (below) the existing `ElementDetail`
 * for the element's full content.
 */
import { useMemo } from "react";
import { ElementDetail } from "@/components/ElementDetail";
import { EmptyState } from "@/components/ui";
import { colors } from "@/styles/theme";
import type { GraphEdge, GraphModel, HealthStatus } from "@/graph/types";

export interface GraphInspectorProps {
  model: GraphModel;
  selectedId: string | null;
  onNavigate: (id: string) => void;
  className?: string;
}

const HEALTH_LABEL: Record<HealthStatus, string> = {
  ok: "Healthy",
  violated: "Violated",
  affected: "Affected",
  // CON-125: the map never says «hole».
  hole: "No implementation or tests",
  bug: "Open bug",
  deprecated: "Deprecated",
};

const HEALTH_COLOR: Record<HealthStatus, string> = {
  ok: colors.accent.success,
  violated: colors.accent.error,
  affected: colors.accent.warning,
  hole: colors.text.muted,
  bug: colors.accent.error,
  deprecated: colors.text.dim,
};

/** Human-readable explanation of *why* a node has the health it has. */
function describeHealth(model: GraphModel, nodeId: string): string {
  const node = model.nodes.find((n) => n.id === nodeId);
  if (!node) return "";

  const incoming = model.edges.filter((e) => e.target === nodeId);
  const outgoing = model.edges.filter((e) => e.source === nodeId);

  switch (node.health) {
    case "bug":
      return "Open, unresolved bug — not yet marked deprecated.";
    case "violated": {
      const direct = incoming.filter((e) => e.relType === "violates");
      if (direct.length > 0) {
        return `Violated by ${direct.map((e) => e.source).join(", ")}.`;
      }
      const fallback = outgoing.filter((e) => e.relType === "derived_from");
      if (fallback.length > 0) {
        return `Derived from open bug ${fallback.map((e) => e.target).join(", ")} (no direct "violates" link).`;
      }
      return "Violated by an open bug.";
    }
    case "affected": {
      const via = outgoing.filter((e) => e.relType === "implements");
      if (via.length > 0) {
        return `Implements violated requirement ${via.map((e) => e.target).join(", ")}.`;
      }
      return "Implements a violated requirement.";
    }
    case "hole":
      return "Leaf requirement with no implementation and no test coverage.";
    case "deprecated":
      return "Marked deprecated.";
    default:
      return "No known issues.";
  }
}

function EdgeGroupList({
  title,
  edges,
  otherIdOf,
  onNavigate,
}: {
  title: string;
  edges: GraphEdge[];
  otherIdOf: (e: GraphEdge) => string;
  onNavigate: (id: string) => void;
}) {
  if (edges.length === 0) return null;

  const byRelType = new Map<string, GraphEdge[]>();
  for (const e of edges) {
    const bucket = byRelType.get(e.relType);
    if (bucket) bucket.push(e);
    else byRelType.set(e.relType, [e]);
  }

  return (
    <div className="detail-section">
      <h3 className="detail-section-title">
        {title} ({edges.length})
      </h3>
      <div className="graph-inspector-edge-groups">
        {[...byRelType.entries()].map(([relType, group]) => (
          <div key={relType} className="graph-inspector-edge-group">
            <span className="rel-role">{relType}</span>
            <div className="detail-link-list">
              {group.map((e) => {
                const otherId = otherIdOf(e);
                return (
                  <button
                    key={e.id}
                    className="detail-link"
                    onClick={() => onNavigate(otherId)}
                    title={otherId}
                  >
                    <span className="rel-target-id">{otherId}</span>
                    {e.role ? <span className="rel-target-title">{e.role}</span> : null}
                  </button>
                );
              })}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export function GraphInspector({
  model,
  selectedId,
  onNavigate,
  className,
}: GraphInspectorProps) {
  const node = useMemo(
    () => model.nodes.find((n) => n.id === selectedId) ?? null,
    [model, selectedId],
  );

  const { incoming, outgoing } = useMemo(() => {
    if (!selectedId) return { incoming: [] as GraphEdge[], outgoing: [] as GraphEdge[] };
    return {
      incoming: model.edges.filter((e) => e.target === selectedId),
      outgoing: model.edges.filter((e) => e.source === selectedId),
    };
  }, [model, selectedId]);

  if (!selectedId) {
    return (
      <div className={`panel graph-inspector ${className || ""}`}>
        <EmptyState message="Select a node to inspect it" />
      </div>
    );
  }

  const reason = node ? describeHealth(model, selectedId) : "";

  return (
    <div className={`panel graph-inspector ${className || ""}`} style={{ overflow: "auto" }}>
      {node && (
        <div className="panel-padded graph-inspector-header">
          <div
            className="graph-inspector-health-badge"
            style={{
              color: HEALTH_COLOR[node.health],
              borderColor: HEALTH_COLOR[node.health],
            }}
          >
            {HEALTH_LABEL[node.health]}
          </div>
          {reason && <p className="graph-inspector-reason">{reason}</p>}

          <EdgeGroupList
            title="Incoming"
            edges={incoming}
            otherIdOf={(e) => e.source}
            onNavigate={onNavigate}
          />
          <EdgeGroupList
            title="Outgoing"
            edges={outgoing}
            otherIdOf={(e) => e.target}
            onNavigate={onNavigate}
          />
        </div>
      )}

      <ElementDetail elementId={selectedId} onNavigate={onNavigate} />
    </div>
  );
}
