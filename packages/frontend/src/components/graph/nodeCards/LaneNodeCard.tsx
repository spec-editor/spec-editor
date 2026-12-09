"use client";

/**
 * LaneNodeCard — the `laneNode` type: a lane (actor) header node.
 *
 * @implements COM-1108
 */
import { Handle, Position, type NodeProps } from "@xyflow/react";

import type { GraphNodeData } from "@/graph/types";

export function LaneNodeCard({ data, isConnectable }: NodeProps) {
  const node = data as unknown as GraphNodeData;
  return (
    <div
      data-spec-id="CON-183"
      data-testid="lane-node-card"
      data-collapsed={node.collapsed ? "true" : "false"}
      className="graph-node-card graph-node-card--lane"
      title={`${node.id} — ${node.title}`}
    >
      <Handle type="target" position={Position.Left} isConnectable={isConnectable} style={{ opacity: 0 }} />
      <div className="graph-node-card__title">{node.title}</div>
      <Handle type="source" position={Position.Right} isConnectable={isConnectable} style={{ opacity: 0 }} />
    </div>
  );
}
