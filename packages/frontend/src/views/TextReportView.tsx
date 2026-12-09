"use client";

/**
 * TextReportView — the text report (design × text): the hierarchical
 * aspect → parent → element table that used to be the Trace view's default.
 *
 * @implements WID-116, COM-1531
 */
import { useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementList } from "@/mcp/elementList";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { uiText } from "@/config/uiPresentation";
import type { ElementSummary } from "@/graph/types";
import type { ViewComponentProps } from "@/shell/types";
import { TraceReport } from "./TraceReport";
import { isTraceElement } from "./traceScope";

export function TextReportView({ selectedId, onSelect }: ViewComponentProps) {
  const mcp = useMcp();
  const [elements, setElements] = useState<ElementSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    fetchElementList<{ elements: ElementSummary[] }>(mcp)
      .then((r) => !cancelled && setElements(r.elements ?? []))
      .catch((e: unknown) => !cancelled && setError(e instanceof Error ? e.message : "Failed to load elements"));
    return () => {
      cancelled = true;
    };
  }, [mcp, nonce]);

  const win = typeof window === "undefined" ? undefined : new URLSearchParams(window.location.search).get("window");
  return (
    <div className="trace-map-view" data-testid="view-text-report" data-spec-id="WID-116">
      {error ? (
        <ErrorBanner message={error} hint={uiText("traceMapMcpHint")} onRetry={() => setNonce((n) => n + 1)} />
      ) : !elements ? (
        <LoadingState message={uiText("traceMapLoading")} source={uiText("sourceElementList")} onRetry={() => setNonce((n) => n + 1)} />
      ) : (
        <TraceReport
          elements={elements.filter(isTraceElement)}
          selectedId={selectedId}
          onSelect={onSelect}
          window={win ?? undefined}
        />
      )}
    </div>
  );
}
