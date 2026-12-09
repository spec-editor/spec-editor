"use client";

/**
 * views/element/CriterionPanel.tsx — right column of design × text: the full
 * acceptance criterion picked by a click on its row in the element card.
 *
 * @implements CON-096
 */
import { useSyncExternalStore } from "react";
import { uiText } from "@/config/uiPresentation";

export interface CriterionRequest {
  elementId: string;
  id?: string;
  kind?: string;
  expected?: string;
  command?: string;
  judge_prompt?: string;
  result?: string;
  ts?: string | null;
}

let request: CriterionRequest | null = null;
const listeners = new Set<() => void>();

export function openCriterion(next: CriterionRequest | null): void {
  request = next;
  for (const l of listeners) l();
}

export function CriterionPanel({ elementId }: { elementId: string }) {
  const c = useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => request,
    () => request,
  );
  if (!c || c.elementId !== elementId) return null;
  return (
    <section className="element-design-text-panel" data-spec-id="CON-096" data-testid="design-criterion-panel">
      <h4>
        {uiText("cardCriterion")} <span data-testid="design-criterion-id">{c.id}</span>{" "}
        <span className="element-design-text-meta">{c.kind}</span>
        <button className="toolbar-btn" data-testid="design-criterion-close" onClick={() => openCriterion(null)}>
          {uiText("cardCriterionClose")}
        </button>
      </h4>
      {c.result && (
        <p className="element-design-text-meta">
          {c.result} {c.ts}
        </p>
      )}
      {c.expected && <p data-testid="design-criterion-expected" style={{ whiteSpace: "pre-wrap" }}>{c.expected}</p>}
      {c.command && <pre data-testid="design-criterion-command">{c.command}</pre>}
      {c.judge_prompt && <p data-testid="design-criterion-judge" style={{ whiteSpace: "pre-wrap" }}>{c.judge_prompt}</p>}
    </section>
  );
}
