"use client";

/**
 * views/board/CardPriorityPanel.tsx — the priority facts of the selected Board
 * card, shown in the right panel (never on the card): priority number (owner
 * rank, or the derived priority when none is set), position in the role queue,
 * what the card waits for, Raise / Lower and the priority log.
 *
 * @implements CON-202
 */
import { useCallback, useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { moveRanks, OWNER_RANK_CHANGED, writeOwnerAttrs } from "./ownerRank";

interface Row {
  element: string;
  source: string | null;
  where_now: { blocked_by?: unknown; [k: string]: unknown };
  owner_rank?: number | null;
  queue_position?: number | null;
  priority?: number | null;
}

interface Payload {
  lanes?: { lane: string; rows: Row[] }[];
}

const idOf = (r: Row) => r.source ?? r.element;

export function CardPriorityPanel({ elementId, window }: { elementId: string; window?: string }) {
  const mcp = useMcp();
  const [lane, setLane] = useState<Row[] | null>(null);
  const [log, setLog] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    mcp
      .callToolJson<Payload>("delivery_board", window ? { window } : {})
      .then((b) => {
        const found = (b.lanes ?? []).find((l) => l.rows.some((r) => r.element === elementId));
        setLane(found ? found.rows : null);
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : "delivery_board failed"));
  }, [mcp, window, elementId]);

  useEffect(() => {
    setLog([]);
    setError(null);
    load();
  }, [load]);

  const row = lane?.find((r) => r.element === elementId);
  if (!row || !lane) return null;

  const step = async (action: "up" | "down") => {
    const ids = [...new Set(lane.map(idOf))];
    const rank = new Map(lane.map((r) => [idOf(r), typeof r.owner_rank === "number" ? r.owner_rank : null]));
    try {
      for (const m of moveRanks(ids.map((id) => ({ id, ownerRank: rank.get(id) ?? null })), idOf(row), action)) {
        await writeOwnerAttrs(mcp, m.id, { owner_rank: m.newRank });
        setLog((l) => [...l, `${m.id}: rank ${m.oldRank ?? "—"} → ${m.newRank}`]);
      }
      load();
      globalThis.dispatchEvent(new Event(OWNER_RANK_CHANGED));
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "rank change failed");
    }
  };

  const priority = typeof row.owner_rank === "number" ? row.owner_rank : row.priority;
  const waits = ([] as unknown[]).concat(row.where_now.blocked_by ?? []).join(", ");
  return (
    <section className="card-priority-panel" data-spec-id="CON-202" data-testid="card-priority-panel">
      <div data-testid="card-priority-number">priority {priority ?? "—"}</div>
      <div data-testid="card-priority-queue">queue position {row.queue_position ?? "—"}</div>
      <div data-testid="card-priority-waits">waits for {waits || "—"}</div>
      <button type="button" className="toolbar-btn" data-testid="card-priority-raise" onClick={() => void step("up")}>Raise</button>
      <button type="button" className="toolbar-btn" data-testid="card-priority-lower" onClick={() => void step("down")}>Lower</button>
      {error && <div role="alert">{error}</div>}
      <ul data-testid="card-priority-log" aria-label="Priority log">
        {log.map((l, i) => <li key={i}>{l}</li>)}
      </ul>
    </section>
  );
}
