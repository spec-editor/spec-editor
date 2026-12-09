"use client";

/**
 * Traced elements — the set of elements with a trace level set, read from the
 * MCP tool `list_trace` (the UI never reads the trace store itself).
 *
 * @implements COM-1334
 */
import { useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";

interface ListTraceResult {
  entries?: { element: string }[];
  error?: string;
}

/**
 * One `list_trace` read per client, shared by every mounted reader (the tree
 * and the card mount at different moments, so in-flight coalescing alone
 * misses). Dropped when the last reader unmounts or the read fails, so a
 * later screen reads afresh.
 *
 * @implements REQ-099
 */
const shared = new WeakMap<object, { readers: number; ids: Promise<Set<string>> }>();

function acquire(mcp: ReturnType<typeof useMcp>): Promise<Set<string>> {
  let entry = shared.get(mcp);
  if (!entry) {
    const ids = mcp
      .callToolJson<ListTraceResult>("list_trace", {})
      .then((r) => new Set((r.entries ?? []).map((e) => e.element)));
    const created = { readers: 0, ids };
    ids.catch(() => {
      if (shared.get(mcp) === created) shared.delete(mcp);
    });
    shared.set(mcp, created);
    entry = created;
  }
  entry.readers++;
  return entry.ids;
}

function release(mcp: ReturnType<typeof useMcp>, ids: Promise<Set<string>>): void {
  const entry = shared.get(mcp);
  if (entry?.ids !== ids || --entry.readers > 0) return;
  // A remount in the same flush (effect re-run) re-acquires before this fires.
  setTimeout(() => {
    if (shared.get(mcp) === entry && entry.readers <= 0) shared.delete(mcp);
  }, 0);
}

/** Ids of every element with a level set (own or inherited); empty on error. */
export function useTracedElementIds(): Set<string> {
  const mcp = useMcp();
  const [ids, setIds] = useState<Set<string>>(() => new Set());
  useEffect(() => {
    let live = true;
    const pending = acquire(mcp);
    pending
      .then((next) => {
        if (live) setIds(next);
      })
      .catch(() => {
        if (live) setIds(new Set());
      });
    return () => {
      live = false;
      release(mcp, pending);
    };
  }, [mcp]);
  return ids;
}

/** `mark_traced_element`: a small mark, not a count. */
export function TracedMark({ testId }: { testId: string }) {
  return (
    <span
      className="element-traced-mark"
      data-spec-id="CON-188"
      data-testid={testId}
      title="Logging enabled"
      aria-label="Logging enabled"
    >
      ●
    </span>
  );
}
