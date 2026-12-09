/**
 * Saved node positions of one profile and scope: localStorage first, then the
 * MCP `get_view_layout`, then the computed layout. A per-node override
 * replaces one position; Re-layout clears both stores.
 *
 * @implements COM-1107
 * @implements COM-1109 — layout_store
 */
import type { Point } from "./layout";

/** MCP client shape used here — `McpClient` or a test double. */
export interface LayoutClient {
  callToolJson<T = unknown>(tool: string, args: Record<string, unknown>): Promise<T>;
}

export type SavedLayout = Record<string, Point>;

const key = (profile: string, scope: string) => `graph-layout:${profile}:${scope}`;

function readLocal(profile: string, scope: string): SavedLayout | null {
  try {
    const raw = window.localStorage.getItem(key(profile, scope));
    return raw ? (JSON.parse(raw) as SavedLayout) : null;
  } catch {
    return null;
  }
}

function writeLocal(profile: string, scope: string, layout: SavedLayout | null): void {
  try {
    if (layout) window.localStorage.setItem(key(profile, scope), JSON.stringify(layout));
    else window.localStorage.removeItem(key(profile, scope));
  } catch {
    /* storage unavailable: the MCP copy still holds */
  }
}

/** Saved positions: localStorage, else the MCP layout; null when neither has one. */
export async function loadLayout(mcp: LayoutClient, profile: string, scope: string): Promise<SavedLayout | null> {
  const local = readLocal(profile, scope);
  if (local) return local;
  try {
    const res = await mcp.callToolJson<{ layout: { positions?: SavedLayout } | null }>("get_view_layout", {
      profile,
      scope,
    });
    return res.layout?.positions ?? null;
  } catch {
    return null;
  }
}

/** Saved positions win over the computed ones, node by node. */
export function mergeLayout(computed: Map<string, Point>, saved: SavedLayout | null): Map<string, Point> {
  if (!saved) return computed;
  const merged = new Map(computed);
  for (const [id, p] of Object.entries(saved)) if (merged.has(id)) merged.set(id, p);
  return merged;
}

/** Per-node override: stores one node's position in both stores. */
export async function saveNodePosition(
  mcp: LayoutClient,
  profile: string,
  scope: string,
  id: string,
  point: Point,
): Promise<void> {
  const next = { ...(readLocal(profile, scope) ?? {}), [id]: point };
  writeLocal(profile, scope, next);
  try {
    await mcp.callToolJson("set_view_layout", { profile, scope, layout: { positions: next } });
  } catch {
    /* kept locally */
  }
}

/** Re-layout: clears both stores. */
export async function clearLayout(mcp: LayoutClient, profile: string, scope: string): Promise<void> {
  writeLocal(profile, scope, null);
  try {
    await mcp.callToolJson("set_view_layout", { profile, scope, layout: { positions: {} } });
  } catch {
    /* nothing saved remotely */
  }
}
