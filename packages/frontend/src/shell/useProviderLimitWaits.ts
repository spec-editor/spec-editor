"use client";

/**
 * @implements WID-043
 *
 * The live per-ROLE "waiting out a provider limit" state the Agents inspector
 * and the engine strip render through `ProviderLimitBadge`. The journal pair
 * COM-088 writes is the whole source: `provider/rate_limited` puts the role
 * into the map, `provider/resumed` takes it out again, and both arrive over the
 * same SSE stream (`mcp/useSseEvents.ts`) the rest of the shell already
 * listens on — which is what makes the indicator clear itself without a
 * refetch and without a page reload.
 *
 * A repeated `rate_limited` for a role already waiting is not suppressed here:
 * COM-088 writes at most one per pause, and if a later pause reports a further
 * reset instant the newest event is simply the one on screen.
 */
import { useRef, useState } from "react";
import { useSseEvents, type JournalSseEvent } from "@/mcp/useSseEvents";
import { toProviderLimitWait, type ProviderLimitWait } from "@/domain/provider-limit-wait";

/** The roles currently waiting out a limit, keyed by role as the journal names it. */
export type ProviderLimitWaits = Readonly<Record<string, ProviderLimitWait>>;

export function useProviderLimitWaits(): ProviderLimitWaits {
  const [byRole, setByRole] = useState<Record<string, ProviderLimitWait>>({});
  // The last sequence number folded in, so a replayed stream cannot resurrect
  // a wait a later `resumed` already lifted.
  const lastSeq = useRef(-1);

  useSseEvents({
    onJournalEvent: (data: JournalSseEvent) => {
      const event = toProviderLimitWait(data);
      if (!event) return;
      if (typeof data.seq === "number") {
        if (data.seq <= lastSeq.current) return;
        lastSeq.current = data.seq;
      }
      setByRole((prev) => {
        const { role } = event.wait;
        if (!event.waiting) {
          if (!(role in prev)) return prev;
          const next = { ...prev };
          delete next[role];
          return next;
        }
        return { ...prev, [role]: event.wait };
      });
    },
  });

  return byRole;
}
