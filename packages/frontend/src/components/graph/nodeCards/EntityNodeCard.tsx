"use client";

/**
 * EntityNodeCard — an ER entity drawn as a card with one row per embedded
 * child (`data.rows`, folded in by `applyProfile`), with `Handle`s on both sides.
 *
 * @implements COM-1108
 */
import { Handle, Position, type NodeProps } from "@xyflow/react";

import type { GraphNodeData } from "@/graph/types";

export function EntityNodeCard({ data, selected, isConnectable }: NodeProps) {
  const node = data as unknown as GraphNodeData;
  return (
    <div
      data-spec-id="CON-182"
      data-testid="entity-node-card"
      className={`graph-node-card graph-node-card--entity${selected ? " graph-node-card--selected" : ""}`}
      title={`${node.id} — ${node.title}`}
    >
      <Handle type="target" position={Position.Left} isConnectable={isConnectable} style={{ opacity: isConnectable ? 1 : 0 }} />
      <div className="graph-node-card__top">
        <span className="graph-node-card__id">{node.id}</span>
      </div>
      <div className="graph-node-card__title">{node.title}</div>
      <ul className="graph-node-card__rows" style={{ listStyle: "none", margin: 0, padding: 0 }}>
        {(node.rows ?? []).map((row) => (
          <li key={row.id} data-testid="entity-row" data-row-id={row.id}>
            <span>{row.title}</span>
            {Object.values(row.values)
              .filter((v) => v !== undefined && v !== null && v !== "")
              .map((v) => ` · ${String(v)}`)
              .join("")}
          </li>
        ))}
      </ul>
      <Handle type="source" position={Position.Right} isConnectable={isConnectable} style={{ opacity: isConnectable ? 1 : 0 }} />
    </div>
  );
}
