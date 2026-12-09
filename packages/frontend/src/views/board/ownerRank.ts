/**
 * views/board/ownerRank.ts — the owner's rank of a feature in the Delivery
 * view: pure move arithmetic plus the write of a rank to the source element.
 * A higher rank is dispatched earlier; no rank sorts after every ranked one.
 *
 * @implements COM-2332
 */
import type { useMcp } from "@/mcp/McpContext";

/** Fired on the global object after a rank write from the right panel; the Board reloads. */
export const OWNER_RANK_CHANGED = "owner-rank-changed";

export type RankAction = "top" | "up" | "down" | "drag" | "pause" | "resume" | "undo";

/** One journalled change: who, which source, old and new rank / paused flag. */
export interface RankChange {
  author: string;
  id: string;
  action: RankAction;
  oldRank: number | null;
  newRank: number | null;
  oldPaused: boolean;
  newPaused: boolean;
}

export interface Ranked {
  id: string;
  ownerRank: number | null;
}

/** Dispatch order: higher owner rank first, unranked last; ties keep their order. */
export function orderByRank<T extends { ownerRank: number | null }>(rows: T[]): T[] {
  const key = (r: T) => (r.ownerRank == null ? Number.NEGATIVE_INFINITY : r.ownerRank);
  return rows.map((r, i) => ({ r, i })).sort((a, b) => key(b.r) - key(a.r) || a.i - b.i).map((x) => x.r);
}

/**
 * Ranks after moving `id` within the displayed `rows`: the whole order is
 * re-ranked top-down (top = length - 1) and only the changed ones returned.
 */
export function moveRanks(
  rows: Ranked[],
  id: string,
  action: "top" | "up" | "down" | "drag",
  index = 0,
): Array<{ id: string; oldRank: number | null; newRank: number }> {
  const order = rows.map((r) => r.id);
  const at = order.indexOf(id);
  if (at < 0) return [];
  const target = action === "top" ? 0 : action === "up" ? at - 1 : action === "down" ? at + 1 : index;
  const rest = order.filter((x) => x !== id);
  rest.splice(Math.max(0, Math.min(target, rest.length)), 0, id);
  const old = new Map(rows.map((r) => [r.id, r.ownerRank]));
  return rest
    .map((sid, i) => ({ id: sid, oldRank: old.get(sid) ?? null, newRank: rest.length - 1 - i }))
    .filter((c) => c.oldRank !== c.newRank);
}

/** Writes owner_rank / owner_paused onto a source; the write is journalled by the model. */
export async function writeOwnerAttrs(
  mcp: ReturnType<typeof useMcp>,
  id: string,
  patch: { owner_rank?: number | null; owner_paused?: boolean },
  options?: { bestEffort?: boolean },
): Promise<void> {
  try {
    const el = await mcp.callToolJson<{ aspect: string; element_type: string; title: string; derived_from?: string[]; attributes?: Record<string, unknown> }>("read_element", { element_id: id });
    if (el.aspect !== "sources") return;
    const attributes: Record<string, unknown> = { ...(el.attributes ?? {}), ...patch };
    if (patch.owner_rank === null) delete attributes.owner_rank;
    await mcp.callToolJson("write_element", {
      id, intent: "update", aspect: el.aspect, element_type: el.element_type, title: el.title,
      derived_from: el.derived_from ?? [], attributes,
    });
  } catch (e: unknown) {
    if (options?.bestEffort) return;
    throw e;
  }
}
