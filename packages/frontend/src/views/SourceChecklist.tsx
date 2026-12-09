"use client";

/**
 * Source checklist controls: the per-source checklist in the source card (WID-079)
 * and the counts line shown on the source rows of Report (WID-116). All counts come from `buildSourceChecklist`.
 *
 * @implements CON-157, CON-158
 */
import { useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementList } from "@/mcp/elementList";
import { useSelection } from "@/shell/selection";
import type { ElementSummary } from "@/graph/types";
import {
  analysisElementIds,
  buildSourceChecklist,
  sourceCountsLine,
  type AttributesById,
  type ChecklistElement,
  type SourceChecklist,
} from "./sourceChecklistModel";

export function SourceCountsLine({ checklist }: { checklist: SourceChecklist }) {
  return (
    <span data-testid="source-counts" data-spec-id="CON-158" data-ready={checklist.counts.ready} data-to-correct={checklist.counts.toCorrect} data-new={checklist.counts.new} data-confirmed={checklist.counts.confirmed}>
      {checklist.analysed ? sourceCountsLine(checklist.counts) : "No analysis yet"}
    </span>
  );
}

function ElementLine({ e, onSelect }: { e: ChecklistElement; onSelect: (id: string) => void }) {
  return (
    <li data-testid="source-checklist-element" data-element-id={e.id ?? e.key} data-state={e.state}>
      {e.id ? (
        <button type="button" style={{ all: "unset", cursor: "pointer" }} onClick={() => onSelect(e.id as string)}>{e.id}</button>
      ) : (
        <span>{e.title}</span>
      )}
      {" "}· <span data-testid="source-checklist-state">{e.state}</span>
      {" "}· stage: {e.stage} · acceptance: {e.acceptance}
    </li>
  );
}

/** The checklist of one selected source: a row per source point, covering elements under it. */
export function SourceChecklistPanel({ checklist, onSelect }: { checklist: SourceChecklist; onSelect: (id: string) => void }) {
  return (
    <section data-testid="source-card-checklist-panel" data-spec-id="CON-157" data-source-id={checklist.sourceId} style={{ padding: 8 }}>
      <h3 className="report-section-title">Checklist of {checklist.sourceId}</h3>
      <p data-testid="report-source-checklist-counts" style={{ margin: "4px 0" }}><SourceCountsLine checklist={checklist} /></p>
      {!checklist.analysed ? (
        <p>The source has no analysis yet.</p>
      ) : (
        <>
          {checklist.rows.map((r) => (
            <div key={r.point} data-testid="source-checklist-row" data-point={r.point}>
              <strong>{r.point}</strong> {r.text}
              <ul>
                {r.elements.length === 0 ? <li>No covering element</li> : r.elements.map((e) => <ElementLine key={e.key} e={e} onSelect={onSelect} />)}
              </ul>
            </div>
          ))}
          {checklist.loose.length > 0 && (
            <div data-testid="source-checklist-loose">
              <strong>Elements without a point row</strong>
              <ul>{checklist.loose.map((e) => <ElementLine key={e.key} e={e} onSelect={onSelect} />)}</ul>
            </div>
          )}
        </>
      )}
    </section>
  );
}

/** Loads the analysis facts of one source and builds its checklist. */
export function useSourceChecklist(sourceId: string): SourceChecklist | null {
  const mcp = useMcp();
  const [checklist, setChecklist] = useState<SourceChecklist | null>(null);
  useEffect(() => {
    let live = true;
    setChecklist(null);
    (async () => {
      const own = await mcp.callToolJson<{ attributes?: AttributesById }>("element_attributes", { element_ids: [sourceId] });
      const ids = analysisElementIds(own.attributes?.[sourceId]);
      const [list, rest] = await Promise.all([
        fetchElementList<{ elements: ElementSummary[] }>(mcp),
        ids.length ? mcp.callToolJson<{ attributes?: AttributesById }>("element_attributes", { element_ids: ids }) : Promise.resolve({ attributes: {} }),
      ]);
      if (live) setChecklist(buildSourceChecklist(sourceId, list.elements ?? [], { ...rest.attributes, ...own.attributes }));
    })().catch(() => live && setChecklist(null));
    return () => { live = false; };
  }, [mcp, sourceId]);
  return checklist;
}

/** The source card: the counts line and the checklist of the source. */
export function SourceCardCounts({ sourceId }: { sourceId: string }) {
  const checklist = useSourceChecklist(sourceId);
  const { selectElement } = useSelection();
  if (!checklist) return null;
  return (
    <div data-testid="source-card-checklist" data-spec-id="CON-157">
      <p data-testid="source-card-counts" className="element-design-text-updated"><SourceCountsLine checklist={checklist} /></p>
      <SourceChecklistPanel checklist={checklist} onSelect={selectElement} />
    </div>
  );
}
