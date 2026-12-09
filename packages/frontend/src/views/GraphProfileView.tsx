"use client";

/**
 * GraphProfileSwitch / GraphProfileCanvas — the profile switch of the graph
 * view and the canvas of the profile picked in it.
 *
 * @implements COM-1094 — the switch offers what `useGraphProfiles()` resolves.
 * @implements COM-1095 — a profile that names a registered node renderer is
 * drawn with that component.
 */
import { useEffect, useMemo, useState } from "react";
import { GraphCanvas, type NodeRenderer } from "@/components/graph/GraphCanvas";
import { pluginNodeCard } from "@/components/graph/nodeCards/PluginNodeCard";
import { buildGraph } from "@/graph/model";
import { layeredLayout, type Point } from "@/graph/layout";
import type { ElementSummary, GraphModel } from "@/graph/types";
import { useNodeRenderers } from "@/shell/registry";
import type { GraphProfile } from "@/shell/types";

export interface GraphProfileSwitchProps {
  profiles: GraphProfile[];
  activeId: string | null;
  /** Picking the active profile again returns to the plain view (`null`). */
  onChange: (id: string | null) => void;
}

export function GraphProfileSwitch({ profiles, activeId, onChange }: GraphProfileSwitchProps) {
  return (
    <div className="trace-map-budget" data-spec-id="WID-159" data-testid="graph-profile-switch">
      {profiles.map((p) => (
        <button
          data-spec-id="CON-194"
          key={p.id}
          className={`toolbar-btn${p.id === activeId ? " active" : ""}`}
          data-profile-id={p.id}
          aria-pressed={p.id === activeId}
          onClick={() => onChange(p.id === activeId ? null : p.id)}
        >
          {p.label}
        </button>
      ))}
    </div>
  );
}

export interface GraphProfileCanvasProps {
  profile: GraphProfile;
  elements: ElementSummary[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}

export function GraphProfileCanvas({ profile, elements, selectedId, onSelect }: GraphProfileCanvasProps) {
  const renderers = useNodeRenderers();
  const registered = profile.nodeRenderer ? renderers[profile.nodeRenderer] : undefined;

  const model = useMemo<GraphModel>(() => {
    const built = buildGraph(elements.filter((el) => el.aspect === profile.aspect));
    return { ...built, dangling: [] };
  }, [elements, profile.aspect]);

  const [laidOut, setLaidOut] = useState<{ model: GraphModel; positions: Map<string, Point> } | null>(null);
  useEffect(() => {
    let cancelled = false;
    layeredLayout.layout(model).then((positions) => {
      if (!cancelled) setLaidOut({ model, positions });
    });
    return () => {
      cancelled = true;
    };
  }, [model]);

  if (!laidOut) return null;
  return (
    <GraphCanvas
      key={profile.id}
      model={laidOut.model}
      positions={laidOut.positions}
      selectedId={selectedId}
      onSelect={onSelect}
      nodeRenderer={registered ? (pluginNodeCard(registered) as NodeRenderer) : undefined}
      rendererKey={profile.nodeRenderer}
    />
  );
}
