/**
 * Connection rules for the editable graph canvas.
 *
 * Pure functions over the methodology and the loaded graph: neither function
 * calls an MCP tool.
 *
 * @implements COM-1100
 */
import { relationshipTypesFor } from "@/edit/model";
import type { MethodologyRelationshipType, MethodologyResult } from "@/edit/types";
import type { GraphModel, GraphNodeData } from "@/graph/types";

export interface AllowedRelTypes {
  types: MethodologyRelationshipType[];
  /** Set when `types` is empty: names the rule that refused the connection. */
  refusal?: string;
}

/** @implements COM-1100 — allowed_rel_types(methodology, sourceNode, targetNode, model) */
export function allowedRelTypes(
  methodology: MethodologyResult | null | undefined,
  sourceNode: Pick<GraphNodeData, "id" | "aspect">,
  targetNode: Pick<GraphNodeData, "id" | "aspect">,
  model: Pick<GraphModel, "edges">,
): AllowedRelTypes {
  const candidates = relationshipTypesFor(methodology, sourceNode.aspect);
  if (candidates.length === 0) {
    return { types: [], refusal: `No relationship type is declared from aspect "${sourceNode.aspect}"` };
  }
  const reasons: string[] = [];
  const types = candidates.filter((rt) => {
    if (!rt.target_aspects.includes(targetNode.aspect)) {
      reasons.push(`target_aspects: "${rt.name}" does not allow target aspect "${targetNode.aspect}"`);
      return false;
    }
    const same = model.edges.filter((e) => e.relType === rt.name);
    if (rt.cardinality === "1-to-1") {
      const linked = same.some((e) =>
        [sourceNode.id, targetNode.id].some((id) => e.source === id || e.target === id),
      );
      if (linked) {
        reasons.push(`cardinality 1-to-1: "${rt.name}" already links the source or the target`);
        return false;
      }
    } else if (rt.cardinality === "1-to-many") {
      if (same.some((e) => e.target === targetNode.id)) {
        reasons.push(`cardinality 1-to-many: the target already has an incoming "${rt.name}" edge`);
        return false;
      }
    }
    return true;
  });
  return types.length > 0 ? { types } : { types, refusal: reasons.join("; ") };
}

export interface ConnectChoice {
  /** The type to connect with directly, or null when nothing is allowed. */
  defaultType: MethodologyRelationshipType | null;
  /** Allowed types for the mini picker; set only when the default is not allowed. */
  picker?: MethodologyRelationshipType[];
}

/** @implements COM-1100 — the profile's `flow` type is the default, else the first edge type; a mini picker offers the allowed types when the default is refused. */
export function chooseConnectType(
  allowed: AllowedRelTypes,
  profile: { flow?: string; edges: readonly string[] },
): ConnectChoice {
  if (allowed.types.length === 0) return { defaultType: null };
  const wanted = profile.flow ?? profile.edges[0];
  const def = allowed.types.find((t) => t.name === wanted);
  return def ? { defaultType: def } : { defaultType: null, picker: allowed.types };
}
