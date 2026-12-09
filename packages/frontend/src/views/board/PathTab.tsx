"use client";

/**
 * The «Path» tab of the Delivery inspector: the critical path of the
 * selected feature from now to Done, highlighted, with a BLOCKS step and a
 * banner of the blocking prerequisites. Reloads from the event stream.
 *
 * @implements CON-175
 * @implements CON-176
 * @implements CON-177
 * @implements REQ-425
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { journalReloadChannel } from "@/mcp/journalReloadChannel";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { buildFeatureRows, type FeatureSourceRow } from "./featureRows";
import { featureOf, pathChain } from "./pathChain";
import { formatWhen } from "./DeliveryColumns";
import { fmtTime } from "./usage";

type PrerequisitesPayload = {
  prerequisites: Array<{ id: string; stage?: string }>;
  waits: Array<{ kind: string; plan_id?: string; waits_for?: string[]; provider?: string; question_id?: string }>;
};

// WID-143: a Board card's Path link asks the inspector to open on this tab.
const PATH_TAB_EVENT = "delivery-open-path-tab";
let requestedPath: string | null = null;

/** @implements WID-143 — the card's Path link opens the Path tab of its feature. */
export function requestPathTab(id: string): void {
  requestedPath = id;
  window.dispatchEvent(new CustomEvent(PATH_TAB_EVENT, { detail: id }));
}

/** True when the Path tab was requested for `id` and not yet consumed. */
export function pathTabRequested(id: string): boolean {
  return requestedPath === id;
}

/**
 * Consumes a pending request for `id` (calling `open`), then calls `open` on
 * every later request for `id` while its inspector is already shown.
 */
export function onPathTabRequest(id: string, open: () => void): () => void {
  const take = () => {
    if (requestedPath !== id) return;
    requestedPath = null;
    open();
  };
  take();
  const listener = (e: Event) => { if ((e as CustomEvent<string>).detail === id) take(); };
  window.addEventListener(PATH_TAB_EVENT, listener);
  return () => window.removeEventListener(PATH_TAB_EVENT, listener);
}

export function PathTab({ elementId, window, onNavigate }: { elementId: string; window?: string; onNavigate?: (id: string) => void }) {
  const mcp = useMcp();
  const [lanes, setLanes] = useState<Array<{ lane: string; rows: FeatureSourceRow[] }> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    setError(null);
    return mcp.callToolJson<{ lanes: Array<{ lane: string; rows: FeatureSourceRow[] }> }>("delivery_board", { window })
      .then((p) => setLanes(p.lanes))
      .catch((e: unknown) => setError(e instanceof Error ? e.message : "delivery_board failed"));
  }, [mcp, window]);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => journalReloadChannel.subscribe(["elements", "delivery"], load), [load]);

  const [waits, setWaits] = useState<PrerequisitesPayload | null>(null);
  useEffect(() => {
    const loadWaits = () => mcp.callToolJson<PrerequisitesPayload>("prerequisites_get", { element_id: elementId })
      .then(setWaits)
      .catch(() => setWaits(null));
    void loadWaits();
    return journalReloadChannel.subscribe(["elements", "delivery"], loadWaits);
  }, [mcp, elementId]);

  const chain = useMemo(() => {
    if (!lanes) return null;
    const rows = buildFeatureRows(lanes);
    const f = featureOf(rows, elementId);
    return f ? pathChain(f, rows) : undefined;
  }, [lanes, elementId]);

  if (error) return <ErrorBanner message={error} hint="delivery_board" onRetry={() => void load()} />;
  if (chain === null) return <LoadingState source="delivery_board" onRetry={() => void load()} />;
  if (!chain) return <div data-spec-id="WID-155"><p className="empty-state" data-spec-id="CON-175" data-testid="path-empty">No delivery path for {elementId}.</p></div>;

  return (
    <div data-spec-id="WID-155" data-testid="path-tab">
      {chain.blockers > 0 && (
        <div role="alert" data-spec-id="CON-176" data-testid="path-blockers-banner">
          {chain.blockers} {chain.blockers === 1 ? "prerequisite blocks" : "prerequisites block"} this feature
        </div>
      )}
      {waits && (waits.prerequisites.length > 0 || waits.waits.length > 0) && (
        <div data-testid="path-waits">
          {waits.prerequisites.map((p) => (
            <div key={p.id} data-testid="path-prerequisite">
              Waits for {p.id}{p.stage ? ` (${p.stage})` : ""}
            </div>
          ))}
          {waits.waits.map((w, i) => (
            <div key={i} data-testid="path-wait" data-kind={w.kind}>
              {w.kind.replace("_", " ")}{w.plan_id ? ` ${w.plan_id}` : ""}{w.provider ? ` ${w.provider}` : ""}{w.question_id ? ` ${w.question_id}` : ""}{w.waits_for?.length ? `: ${w.waits_for.join(", ")}` : ""}
            </div>
          ))}
        </div>
      )}
      <ol data-spec-id="CON-175" className="path-chain" data-testid="path-chain" style={{ listStyle: "none", padding: 0 }}>
        {chain.steps.map((s) => (
          <li key={s.key} data-testid="path-step" data-state={s.state} className="path-step critical" style={{ borderLeft: "3px solid currentColor", paddingLeft: 8, marginBottom: 6 }}>
            <button type="button" className="toolbar-btn" data-testid="path-step-link" onClick={() => onNavigate?.(s.link)}>{s.label}</button>{" "}
            <span data-testid="path-step-state">{s.state.replace("_", " ")}</span>
            {s.time && <span data-testid="path-step-time"> · {formatWhen(s.time)}</span>}
            <span data-testid="path-step-duration"> · {fmtTime(s.timeS)}</span>
            {s.blocks && <strong data-spec-id="CON-176" data-testid="path-step-blocks"> BLOCKS: {s.blocks}</strong>}
          </li>
        ))}
      </ol>
    </div>
  );
}
