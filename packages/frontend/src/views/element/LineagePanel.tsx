"use client";

/**
 * views/element/LineagePanel.tsx — right column of design × text: the parent
 * chain up to the root, then siblings, then children, one row each with id,
 * title and status.
 *
 * @implements WID-079
 * @implements CON-054
 * @implements REQ-418 — a lineage-less element gets an empty state that names it
 * @implements CON-097 — parents inline, first 8 siblings by id, status as colour
 * @implements CON-209 — lineage status dot carries data-status for tested colour
 * @implements COM-515 — all children use the page's shared tree batch;
 * named journal events refresh it at most once per 500 ms, without child card calls
 */
import { memo, useEffect, useMemo, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementTree, invalidateElementList } from "@/mcp/elementList";
import { elementUpdateChannel } from "@/mcp/elementUpdateChannel";
import { CARD_TIMEOUT_MS } from "@/components/ViewCard";
import { ErrorBanner, LoadingState } from "@/components/ui";
import { uiText } from "@/config/uiPresentation";
import { readTreeFilterStateFromUrl } from "@/components/sidebar/treeFilterUrl";

interface TreeEl {
  id: string;
  title?: string;
  status?: string;
  parent?: string | null;
  children?: string[];
}

const SIBLING_LIMIT = 8;

export function lineageRows(els: TreeEl[], id: string) {
  const byId = new Map(els.map((e) => [e.id, e]));
  const visible = (e: TreeEl & { archived?: boolean; attributes?: { archived?: boolean } }) =>
    e.status !== "deprecated" && e.status !== "archived" && e.archived !== true && e.attributes?.archived !== true;
  const self = byId.get(id);
  const parents: TreeEl[] = [];
  const seen = new Set([id]);
  for (let p = self?.parent; p && byId.has(p) && !seen.has(p); p = byId.get(p)?.parent) {
    seen.add(p);
    parents.unshift(byId.get(p)!);
  }
  const parentEl = self?.parent ? byId.get(self.parent) : undefined;
  const siblings = (parentEl?.children ?? [])
    .filter((s) => s !== id)
    .flatMap((s) => byId.get(s) ?? [])
    .filter(visible);
  const children = (self?.children ?? []).flatMap((c) => byId.get(c) ?? []).filter(visible);
  return { parents: parents.filter(visible), siblings, children };
}

interface LineagePanelProps {
  elementId: string;
  onSelect?: (id: string) => void;
}

export const LineagePanel = memo(function LineagePanel(props: LineagePanelProps) {
  return <LineageRequest key={props.elementId} {...props} />;
});

function LineageRequest({ elementId, onSelect }: LineagePanelProps) {
  const mcp = useMcp();
  const [els, setEls] = useState<TreeEl[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    let sequence = 0;
    let inFlight = false;
    let dirty = false;
    let lastPublish = -Infinity;
    let timer: ReturnType<typeof setTimeout>;
    let refreshTimer: ReturnType<typeof setTimeout> | undefined;
    const source = "list_all_elements";
    const load = (fresh: boolean, background = false) => {
      refreshTimer = undefined;
      inFlight = true;
      dirty = false;
      const mine = ++sequence;
      const settle = (publish: () => void) => {
        if (!live || mine !== sequence) return;
        ++sequence;
        clearTimeout(timer);
        inFlight = false;
        lastPublish = Date.now();
        setLoading(false);
        publish();
        // Keep an update received during the read, even if it failed or
        // timed out. Responses publish at least 500 ms apart under jitter.
        if (dirty) refreshTimer = setTimeout(() => load(true, true), 500);
      };
      const fail = (e: unknown) => settle(() => setError(`${source}: ${e instanceof Error ? e.message : String(e)}`));
      timer = setTimeout(() => {
        fail(uiText("loadingTimeoutBody", { source, seconds: CARD_TIMEOUT_MS / 1000 }));
      }, CARD_TIMEOUT_MS);
      if (!background) {
        setLoading(true);
        setError(null);
      }
      // Do not abort the shared batch on this panel's deadline: sibling
      // readers still own it. A new read must also work after a timeout,
      // without queuing behind an abandoned request that never answered.
      if (fresh) invalidateElementList();
      fetchElementTree<{ elements: TreeEl[] }>(mcp)
        .then((r) => settle(() => {
          setEls(r.elements ?? []);
          setError(null);
        }))
        .catch(fail);
    };
    load(attempt > 0);
    const unsubscribe = elementUpdateChannel.subscribe(elementId, () => {
      if (inFlight) dirty = true;
      else if (refreshTimer === undefined) {
        const delay = lastPublish + 500 - Date.now();
        if (delay > 0) refreshTimer = setTimeout(() => load(true, true), delay);
        else load(true, true);
      }
    });
    return () => {
      live = false;
      unsubscribe();
      clearTimeout(timer);
      clearTimeout(refreshTimer);
    };
  }, [mcp, attempt, elementId]);
  const [all, setAll] = useState(false);
  const showArchive = typeof window !== "undefined" && readTreeFilterStateFromUrl(window).showArchive;
  const rows = useMemo(() => lineageRows(els, elementId), [els, elementId]);
  const visible = (e: TreeEl & { archived?: boolean; attributes?: { archived?: boolean } }) =>
    showArchive || (e.status !== "deprecated" && e.status !== "archived" && e.archived !== true && e.attributes?.archived !== true);
  const parents = rows.parents.filter(visible);
  const allSiblings = rows.siblings.filter(visible);
  const children = rows.children.filter(visible);
  const sorted = [...allSiblings].sort((a, b) => a.id.localeCompare(b.id, undefined, { numeric: true }));
  const siblings = all ? sorted : sorted.slice(0, SIBLING_LIMIT);
  const group = (key: string, label: string, rows: TreeEl[]) =>
    rows.length > 0 && (
      <section data-testid={`lineage-${key}`}>
        <h4>{label}</h4>
        <ul>
          {rows.map((e) => (
            <li key={e.id} data-testid="lineage-row" data-element-id={e.id}>
              <button type="button" className="toolbar-btn" onClick={() => onSelect?.(e.id)}>
                <span className="lineage-status" data-status={e.status} title={e.status} aria-label={e.status} /> {e.id} {e.title}
              </button>
            </li>
          ))}
        </ul>
      </section>
    );
  return (
    <div className="lineage-panel" data-spec-id="CON-054" data-testid="lineage-panel">
      <h3 className="report-section-title">{uiText("lineagePanelTitle")}</h3>
      {loading && <LoadingState source="list_all_elements" timeoutMs={0} />}
      {error && <ErrorBanner message={error} onRetry={() => setAttempt((n) => n + 1)} />}
      {parents.length > 0 && (
        <p data-testid="lineage-parents" data-spec-id="CON-097">
          {parents.map((e, i) => (
            <span key={e.id}>
              {i > 0 && " › "}
              <button type="button" className="toolbar-btn" data-testid="lineage-row" data-element-id={e.id} onClick={() => onSelect?.(e.id)}>
                {e.id}
              </button>
            </span>
          ))}
        </p>
      )}
      {group("siblings", uiText("lineageSiblings"), siblings)}
      {!all && sorted.length > SIBLING_LIMIT && (
        <button type="button" className="toolbar-btn" data-testid="lineage-show-all" onClick={() => setAll(true)}>
          {uiText("lineageShowAll", { n: sorted.length })}
        </button>
      )}
      {group("children", uiText("lineageChildren"), children)}
      {!loading && !error && parents.length + siblings.length + children.length === 0 && (
        <p className="empty-state" data-testid="lineage-empty">{uiText("lineageEmpty", { id: elementId })}</p>
      )}
    </div>
  );
}
