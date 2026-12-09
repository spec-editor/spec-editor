"use client";

/**
 * UmlEdge — an edge of a class or er drawing: UML line ends (hollow triangle
 * for inheritance, filled diamond for composition, open arrow otherwise) or
 * crow's-foot ends (a bar on the "one" side, a foot on the "many" side).
 *
 * @implements COM-1223
 * @implements COM-1299
 * @implements COM-1300 — render_er_crowsfoot: crow's-foot ends for 1, 0..1, 1..*, *.
 */
import { BaseEdge, getSmoothStepPath, type EdgeProps } from "@xyflow/react";

import { colors } from "@/styles/theme";

export type UmlEnd = "triangle" | "diamond" | "hollow-diamond" | "arrow" | "bar" | "crowfoot" | "none";

const GENERALISATION = ["extends", "is_a"];
const COMPOSITION_SOURCE_WHOLE = ["contains"];
const COMPOSITION_TARGET_WHOLE = ["parent"];
const AGGREGATION = ["aggregates", "aggregation"];
const DEPENDENCY = ["depends_on", "references"];

/** Line ends and dash of an edge of `relType` in `notation`. */
export function umlEnds(
  notation: string | undefined,
  relType: string,
): { source: UmlEnd; target: UmlEnd; dashed: boolean; multiplicities: boolean } {
  const base = { dashed: false, multiplicities: false };
  if (notation === "er-crowsfoot") return { ...base, source: "bar", target: "crowfoot" };
  if (GENERALISATION.includes(relType)) return { ...base, source: "none", target: "triangle" };
  if (COMPOSITION_SOURCE_WHOLE.includes(relType)) return { ...base, source: "diamond", target: "none" };
  if (COMPOSITION_TARGET_WHOLE.includes(relType)) return { ...base, source: "none", target: "diamond" };
  if (AGGREGATION.includes(relType)) return { ...base, source: "hollow-diamond", target: "none" };
  if (DEPENDENCY.includes(relType)) return { ...base, dashed: true, source: "none", target: "arrow" };
  return { ...base, multiplicities: true, source: "none", target: "none" };
}

/** SVG shape of `end` at (x, y), pointing along the unit vector (dx, dy) away from the node. */
function endShape(end: UmlEnd, x: number, y: number, dx: number, dy: number, stroke: string) {
  const px = -dy;
  const py = dx;
  const at = (d: number, w: number) => `${x + dx * d + px * w},${y + dy * d + py * w}`;
  const common = { stroke, strokeWidth: 1.5, "data-testid": "uml-edge-end", "data-end": end };
  switch (end) {
    case "triangle":
      return <polygon {...common} fill={colors.bg.panel} points={`${at(0, 0)} ${at(12, 6)} ${at(12, -6)}`} />;
    case "diamond":
      return <polygon {...common} fill={stroke} points={`${at(0, 0)} ${at(7, 5)} ${at(14, 0)} ${at(7, -5)}`} />;
    case "hollow-diamond":
      return <polygon {...common} fill={colors.bg.panel} points={`${at(0, 0)} ${at(7, 5)} ${at(14, 0)} ${at(7, -5)}`} />;
    case "arrow":
      return <polyline {...common} fill="none" points={`${at(10, 5)} ${at(0, 0)} ${at(10, -5)}`} />;
    case "bar":
      return <line {...common} x1={x + dx * 10 + px * 6} y1={y + dy * 10 + py * 6} x2={x + dx * 10 - px * 6} y2={y + dy * 10 - py * 6} />;
    case "crowfoot":
      return <polyline {...common} fill="none" points={`${at(12, 0)} ${at(0, 6)} ${at(12, 0)} ${at(0, -6)} ${at(12, 0)} ${at(0, 0)}`} />;
    default:
      return null;
  }
}

export function UmlEdge({ id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, data }: EdgeProps) {
  const [edgePath] = getSmoothStepPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
    borderRadius: 8,
  });
  const d = (data ?? {}) as { relType?: string; notation?: string; cardinality?: string };
  const ends = umlEnds(d.notation, d.relType ?? "");
  const mult = (d.cardinality ?? "1:1").split(":");
  // Handles sit on the node sides: the line leaves to the right and enters from the left.
  return (
    <g data-spec-id="CON-187" data-testid="uml-edge" data-notation={d.notation}>
      <BaseEdge id={id} path={edgePath} style={{ stroke: colors.text.muted, strokeWidth: 1.5, strokeDasharray: ends.dashed ? "5 4" : undefined }} />
      {ends.multiplicities ? (
        <>
          <text x={sourceX + 6} y={sourceY - 6} fontSize={10} fill={colors.text.muted}>{mult[0]}</text>
          <text x={targetX - 6} y={targetY - 6} fontSize={10} textAnchor="end" fill={colors.text.muted}>{mult[1]}</text>
        </>
      ) : null}
      {endShape(ends.source, sourceX, sourceY, 1, 0, colors.text.muted)}
      {endShape(ends.target, targetX, targetY, -1, 0, colors.text.muted)}
    </g>
  );
}
