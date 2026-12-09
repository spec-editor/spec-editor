"use client";

/**
 * PluginNodeCard — draws a canvas node with a component a plugin registered
 * through `shell.api.registerNodeRenderer`.
 *
 * @implements COM-1095
 */
import { useEffect, useRef, type ReactNode } from "react";
import { Handle, Position, type NodeProps } from "@xyflow/react";

import type { GraphNodeData } from "@/graph/types";
import type { NodeRendererComponent } from "@/shell/types";
import type { RegisteredNodeRenderer } from "./registry";

/** A plugin loaded as a plain script may return a DOM node instead of a React one. */
function DomNode({ node }: { node: Node }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const host = ref.current;
    if (!host) return;
    host.replaceChildren(node);
    return () => host.replaceChildren();
  }, [node]);
  return <div ref={ref} />;
}

function PluginNodeBody({ component, props }: { component: NodeRendererComponent; props: Record<string, unknown> }) {
  const out = component(props) as unknown;
  if (typeof Node !== "undefined" && out instanceof Node) return <DomNode node={out} />;
  return <>{out as ReactNode}</>;
}

const cards = new WeakMap<NodeRendererComponent, RegisteredNodeRenderer>();

/** One stable card per registered component, so React Flow's `nodeTypes` do not change between renders. */
export function pluginNodeCard(component: NodeRendererComponent): RegisteredNodeRenderer {
  let card = cards.get(component);
  if (!card) {
    card = function PluginNodeCard({ id, data, selected, isConnectable }: NodeProps) {
      const node = data as unknown as GraphNodeData;
      return (
        <div data-spec-id="CON-184" data-testid="plugin-node-card" title={`${node.id} — ${node.title}`}>
          <Handle type="target" position={Position.Left} isConnectable={isConnectable} style={{ opacity: 0 }} />
          <PluginNodeBody component={component} props={{ id, label: node.title, data: node, selected: !!selected }} />
          <Handle type="source" position={Position.Right} isConnectable={isConnectable} style={{ opacity: 0 }} />
        </div>
      );
    };
    cards.set(component, card);
  }
  return card;
}
