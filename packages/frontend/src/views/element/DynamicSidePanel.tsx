"use client";

/**
 * views/element/DynamicSidePanel.tsx — right column under media=dynamic: a
 * scenario's steps in next_step order with the lanes each touches (link rule
 * of the «Interaction» tab), otherwise the lineage panel.
 *
 * @implements CON-054
 * @implements CON-029
 * @implements REQ-418
 */
import { useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementList } from "@/mcp/elementList";
import { LineagePanel } from "@/views/element/LineagePanel";
import {
  defaultLanes,
  linkedLanes,
  parseInteractionParams,
  scenarioStepList,
  type ModelElement,
} from "@/views/interaction/interactionModel";

export function DynamicSidePanel({ elementId, onSelect }: { elementId: string; onSelect?: (id: string) => void }) {
  const mcp = useMcp();
  const [els, setEls] = useState<ModelElement[] | null>(null);
  useEffect(() => {
    let live = true;
    fetchElementList<{ elements: ModelElement[] }>(mcp)
      .then((r) => live && setEls(r.elements ?? []))
      .catch(() => live && setEls([]));
    return () => {
      live = false;
    };
  }, [mcp, elementId]);
  if (!els) return null;
  const byId = new Map(els.map((e) => [e.id, e]));
  const self = byId.get(elementId);
  if (self?.aspect === "user_scenarios") {
    const steps = scenarioStepList(self, byId).filter((s) => s.element_type === "step");
    if (steps.length > 0) {
      const params = parseInteractionParams(window.location.search);
      const { rule } = params;
      const lanes = params.lanes.length ? params.lanes : defaultLanes(self.id, steps, els, rule);
      return (
        <div className="scenario-steps" data-spec-id="CON-054" data-testid="scenario-steps">
          <ol>
            {steps.map((s) => (
              <li key={s.id} data-testid="scenario-step" data-element-id={s.id}>
                <button type="button" className="toolbar-btn" onClick={() => onSelect?.(s.id)}>
                  {s.id} {s.title}
                </button>
                <span data-testid="scenario-step-lanes"> — {linkedLanes(s.id, lanes, els, rule).join(", ") || "—"}</span>
              </li>
            ))}
          </ol>
        </div>
      );
    }
  }
  // @implements REQ-418 — any other element, known to the model or not, gets the
  // Lineage column; its empty state names the element.
  return <LineagePanel elementId={elementId} onSelect={onSelect} />;
}
