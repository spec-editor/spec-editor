"use client";

/**
 * UmlNodeCard — a class drawn as a UML class box (name / attributes
 * compartments) or an ER entity drawn as a table with PK/FK markers. Rows are
 * the embedded children folded in by `applyProfile`.
 *
 * @implements COM-1223
 * @implements COM-1300 — render_er_crowsfoot: er entity as a name / name: type table with PK/FK markers.
 * @implements COM-1298 — render_uml_class_node: name+stereotype / attributes / operations compartments.
 */
import { Handle, Position, type NodeProps } from "@xyflow/react";

import type { GraphNodeData, GraphRow } from "@/graph/types";

type Notation = "uml-class" | "er-crowsfoot";

/** `PK` / `FK` when the row's `key` value (or `pk` / `fk` flag) says so. */
export function rowMarker(row: GraphRow): "PK" | "FK" | null {
  const key = String(row.values.key ?? "").toUpperCase();
  if (key === "PK" || row.values.pk === true) return "PK";
  if (key === "FK" || row.values.fk === true) return "FK";
  return null;
}

function rowDetail(row: GraphRow): string {
  return Object.entries(row.values)
    .filter(([k, v]) => !["key", "pk", "fk"].includes(k) && v !== undefined && v !== null && v !== "")
    .map(([, v]) => String(v))
    .join(" : ");
}

const isOperation = (row: GraphRow) => row.values.kind === "operation" || row.values.operation === true;

/** `name: type [1] {unique} = default` — one UML attribute line. */
export function umlAttributeLine(row: GraphRow): string {
  const v = row.values;
  const parts = [v.type !== undefined && v.type !== "" ? `${row.title}: ${v.type}` : row.title];
  if (v.required === true) parts.push("[1]");
  if (v.unique === true) parts.push("{unique}");
  if (v.default !== undefined && v.default !== null && v.default !== "") parts.push(`= ${v.default}`);
  return parts.join(" ");
}

export function UmlNodeCard({ data, selected, isConnectable }: NodeProps) {
  const node = data as unknown as GraphNodeData & { notation?: Notation };
  const er = node.notation === "er-crowsfoot";
  const rows = node.rows ?? [];
  const attributes = er ? rows : rows.filter((r) => !isOperation(r));
  const operations = er ? [] : rows.filter(isOperation);
  const hidden = { opacity: isConnectable ? 1 : 0 };
  return (
    <div
      data-spec-id="CON-185"
      data-testid="uml-node-card"
      data-notation={node.notation}
      className={`graph-node-card graph-node-card--uml${selected ? " graph-node-card--selected" : ""}`}
      title={`${node.id} — ${node.title}`}
    >
      <Handle type="target" position={Position.Left} isConnectable={isConnectable} style={hidden} />
      <div data-testid="uml-compartment-name" style={{ textAlign: er ? "left" : "center", fontWeight: 600 }}>
        {er ? null : <div data-testid="uml-stereotype" style={{ fontSize: "0.8em" }}>«{node.element_type}»</div>}
        {er ? node.title : `${node.id} ${node.title}`}
      </div>
      <ul
        data-testid="uml-compartment-attributes"
        style={{ listStyle: "none", margin: 0, padding: 0, borderTop: "1px solid currentColor" }}
      >
        {attributes.map((row) => {
          const marker = er ? rowMarker(row) : null;
          return (
            <li key={row.id} data-testid="uml-row" data-row-id={row.id}>
              {er ? (
                <b data-testid="uml-row-marker" style={{ display: "inline-block", width: "2em" }}>
                  {marker ?? ""}
                </b>
              ) : null}
              {er ? (
                <>
                  <span>{row.title}</span>
                  {rowDetail(row) ? ` ${rowDetail(row)}` : ""}
                </>
              ) : (
                umlAttributeLine(row)
              )}
            </li>
          );
        })}
      </ul>
      {er ? null : (
        <ul
          data-testid="uml-compartment-operations"
          style={{ listStyle: "none", margin: 0, padding: 0, borderTop: "1px solid currentColor" }}
        >
          {operations.map((row) => (
            <li key={row.id} data-testid="uml-operation">{row.title}</li>
          ))}
        </ul>
      )}
      <Handle type="source" position={Position.Right} isConnectable={isConnectable} style={hidden} />
    </div>
  );
}
