/**
 * Client side of the MCP delta poll protocol (src/mcp/poll_delta.py).
 *
 * @implements REQ-393 — a polled read answers either the full value with a
 * `poll_cursor`, `{ poll_cursor, changes }` against the cursor's snapshot, or
 * `{}` when nothing changed. This module folds those answers into the value
 * the caller would have received from a plain read.
 */

/** Tools whose MCP handlers accept `poll` / `poll_cursor`. */
const POLLED_TOOLS = new Set(["pipeline_status", "projection_get", "tree", "list_all_elements"]);

export interface PollAnswer {
  cursor: string;
  data: unknown;
}

interface PollChange {
  path: Array<string | number>;
  value?: unknown;
  remove?: boolean;
  insert?: boolean;
}

/** @implements REQ-393 — only reads the server keeps snapshots for are polled. */
export function isPolledTool(toolName: string, _args: Record<string, unknown>): boolean {
  return POLLED_TOOLS.has(toolName);
}

/** @implements REQ-504 — the server's refusal of a cursor it no longer holds. */
export function isUnknownCursorRefusal(text: string | undefined): boolean {
  try {
    const error = JSON.parse(text ?? "")?.error;
    return typeof error === "string" && error.startsWith("Unknown poll cursor");
  } catch {
    return false;
  }
}

function applyChange(root: unknown, change: PollChange): unknown {
  if (change.path.length === 0) return change.value;
  let parent: any = root;
  for (const key of change.path.slice(0, -1)) parent = parent[key];
  const last = change.path[change.path.length - 1];
  if (Array.isArray(parent)) {
    const index = Number(last);
    if (change.remove) parent.splice(index, 1);
    else if (change.insert) parent.splice(index, 0, change.value);
    else parent[index] = change.value;
  } else if (change.remove) {
    delete parent[last];
  } else {
    parent[last] = change.value;
  }
  return root;
}

/**
 * Fold a polled answer onto the previous one.
 *
 * @implements REQ-393 — changes are applied, in order, to a copy of the
 * previous value so a concurrent reader's base is never mutated. Returns
 * `undefined` when the answer cannot be folded (no cursor, or a delta with
 * no base); the caller then uses the raw answer.
 */
export function applyPollAnswer(
  answer: Record<string, unknown>,
  previous: PollAnswer | undefined,
): PollAnswer | undefined {
  const { poll_cursor: cursor, ...rest } = answer;
  if (cursor === undefined) {
    return Object.keys(rest).length === 0 ? previous : undefined;
  }
  if (typeof cursor !== "string") return undefined;
  if (!("changes" in rest) || !Array.isArray(rest.changes) || Object.keys(rest).length !== 1) {
    return { cursor, data: rest };
  }
  if (!previous) return undefined;
  let data = structuredClone(previous.data);
  for (const change of rest.changes as PollChange[]) data = applyChange(data, change);
  return { cursor, data };
}
