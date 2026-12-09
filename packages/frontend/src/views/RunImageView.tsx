"use client";

/**
 * Run × image view (`?time=run&media=image&view=lifecycle`). The body is the
 * list of run-time confirmations of the elements in scope (WID-098), with the
 * filter of the two confirmation signs, and — for a selected element — its
 * trace map coloured by those run-time facts. It draws no design-time
 * overview bars and no coverage table: that table lives in Design × Graph
 * Traces only (WID-088). It holds no Trace/Interaction switch: «Interaction»
 * is reached only through column 3 of the axis matrix.
 *
 * @implements SCR-009
 * @implements CON-039
 * @implements WID-098
 */
import { useEffect, useState } from "react";
import type { ViewComponentProps } from "@/shell/types";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementList } from "@/mcp/elementList";
import type { ElementSummary } from "@/graph/types";
import { ErrorBanner, LoadingState } from "@/components/ui";
import { TraceMapView } from "./TraceMapView";
import { RunConfirmations } from "./RunConfirmations";
import { useRunFacts } from "./runFacts";

export function RunImageView(props: ViewComponentProps) {
  const mcp = useMcp();
  const facts = useRunFacts(props.window);
  const [elements, setElements] = useState<ElementSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    fetchElementList<{ elements: ElementSummary[] }>(mcp)
      .then((r) => live && setElements(r.elements ?? []))
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : "Failed to load elements"));
    return () => {
      live = false;
    };
  }, [mcp]);

  const elementSelected = !!props.selectedId && !!elements?.some((e) => e.id === props.selectedId);

  return (
    <div data-testid="view-run-image" data-spec-id="SCR-009">
      {error ? (
        <ErrorBanner message={error} />
      ) : !elements ? (
        <LoadingState message="Loading elements…" />
      ) : (
        <RunConfirmations elements={elements} selectedId={props.selectedId} facts={facts} onSelect={props.onSelect} />
      )}
      {elementSelected && <TraceMapView selectedId={props.selectedId} onSelect={props.onSelect} runFacts={facts} />}
    </div>
  );
}
