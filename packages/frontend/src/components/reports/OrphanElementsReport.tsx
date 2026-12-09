/**
 * OrphanElementsReport — detail report opened from the Metrics Dashboard's
 * Orphan Elements card: the list of elements with no incoming or outgoing
 * relationships. Selects on `list_all_elements`'s per-element `is_unlinked`
 * flag (WID-061's detection) — the same detection the Orphans metric card's
 * own count and the requirements tree's "no relations" filter already rely
 * on, so this report's list is always consistent with the value shown on
 * the card. Scoped by the aspect chip filter (`aspectFilter`) active on
 * SCR-006 when the report was opened.
 *
 * @implements CON-013
 *
 * @implements REQ-038 — reads the page load's single (unfiltered)
 * `list_all_elements` response and filters client-side. Asking the server
 * for the `unlinked_only` slice instead would be a second round-trip for
 * this page load, since the dashboard this report opens from has already
 * fetched the full list.
 */
"use client";

import { useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementTree } from "@/mcp/elementList";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { DetailReportShell } from "./DetailReportShell";
import { ReportElementList, type ReportElement } from "./ReportElementList";

interface Props {
  onBack: () => void;
  onNavigate?: (id: string) => void;
  /** CON-013: scope to this aspect chip filter's elements; `null`/omitted
   * for every aspect. */
  aspectFilter?: string | null;
}

export function OrphanElementsReport({ onBack, onNavigate, aspectFilter = null }: Props) {
  const mcp = useMcp();
  const [elements, setElements] = useState<ReportElement[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    // REQ-038: shared with the rest of this page load's readers.
    fetchElementTree<{ elements: (ReportElement & { is_unlinked?: boolean })[] }>(mcp)
      .then((res) => {
        if (!cancelled) {
          setElements(
            (res.elements || []).filter(
              (e) => e.is_unlinked && (!aspectFilter || e.aspect === aspectFilter),
            ),
          );
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Failed to load orphan elements");
        }
      });
    return () => {
      cancelled = true;
    };
  }, [mcp, aspectFilter]);

  return (
    <DetailReportShell title="Orphan Elements Report" onBack={onBack}>
      {error ? (
        <ErrorBanner message={error} />
      ) : elements === null ? (
        <LoadingState message="Loading orphan elements..." />
      ) : (
        <ReportElementList
          elements={elements}
          onNavigate={onNavigate}
          emptyMessage="No orphan elements — every element has at least one relationship."
        />
      )}
    </DetailReportShell>
  );
}
