"use client";

/**
 * Design × dynamic tab «Delivery»: the delivery board, narrowed to the
 * selected element's subtree; no stage strip above the lanes (stages live in the Path tab) — CON-203.
 * With an element selected, the way back to all cards: breadcrumb, «✕ All
 * cards», Esc and browser history (Back/Forward); the last selected card
 * stays highlighted.
 *
 * @implements WID-084
 * @implements WID-089
 * @implements CON-203
 * @implements CON-170 — the switch reads Features | Board | Benchmark.
 * @implements CON-172 — a Features title click selects the feature; the breadcrumb shows its path on every tab.
 * @implements COM-2118 — tabs a plugin registers for this view (Benchmark) sit next to the board.
 */
import { useCallback, useEffect, useState } from "react";
import type { ViewComponentProps } from "@/shell/types";
import { useViewTabs } from "@/shell/registry";
import { useSelection } from "@/shell/selection";
import { DeliveryBoard } from "./DeliveryBoard";
import { DeliveryFeatures } from "./DeliveryFeatures";

const HISTORY_KEY = "deliverySelected";
const BOARD_TAB = "board";
const FEATURES_TAB = "features";

export function DeliveryTabView(props: ViewComponentProps) {
  const { selectedId, onSelect, window: observationWindow } = props;
  const tabs = useViewTabs("delivery");
  const [tabId, setTabId] = useState(BOARD_TAB);
  const ActiveTab = tabs.find((t) => t.id === tabId)?.component;
  const shownTab = tabId === FEATURES_TAB ? FEATURES_TAB : ActiveTab ? tabId : BOARD_TAB;
  const { selectElement } = useSelection();
  const [lastSelected, setLastSelected] = useState<string | null>(selectedId);
  useEffect(() => {
    if (selectedId) setLastSelected(selectedId);
  }, [selectedId]);

  const push = useCallback((id: string | null) => {
    window.history.pushState({ ...(window.history.state ?? {}), [HISTORY_KEY]: id }, "");
  }, []);
  // Tag the entry the view was opened on (an element or the full board), so Back returns to it.
  // @implements CON-129
  useEffect(() => {
    const st = window.history.state as Record<string, unknown> | null;
    if (!(st && HISTORY_KEY in st)) window.history.replaceState({ ...(st ?? {}), [HISTORY_KEY]: selectedId ?? null }, "");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const open = useCallback((id: string) => {
    if (id !== selectedId) push(id);
    onSelect(id);
  }, [onSelect, push, selectedId]);
  const back = useCallback(() => {
    push(null);
    selectElement(null);
  }, [push, selectElement]);
  const handleReorder = useCallback((movedId: string) => {
    setLastSelected(movedId);
    if (selectedId && selectedId !== movedId) {
      push(null);
      selectElement(null);
    }
  }, [push, selectElement, selectedId]);

  useEffect(() => {
    const onPop = (e: PopStateEvent) => {
      const st = e.state as Record<string, string | null> | null;
      if (!st || !(HISTORY_KEY in st)) return;
      selectElement(st[HISTORY_KEY]);
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, [selectElement]);

  useEffect(() => {
    if (!selectedId) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") back();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selectedId, back]);

  return (
    <div data-spec-id="WID-084" data-testid="view-delivery">
      <div role="tablist" aria-label="Delivery tabs" data-testid="delivery-tabs" style={{ display: "flex", gap: 4, marginBottom: 8 }}>
          {[{ id: FEATURES_TAB, label: "Features", tip: "One row per open feature or bug." }, { id: BOARD_TAB, label: "Board", tip: "Where every element in flight is now, by lane." }, ...tabs].map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={shownTab === t.id}
              className={`toolbar-btn${shownTab === t.id ? " active" : ""}`}
              title={t.tip}
              onClick={() => setTabId(t.id)}
              data-testid={`delivery-tab-${t.id}`}
            >
              {t.label}
            </button>
          ))}
        </div>
      {/* CON-172: the breadcrumb shows on every tab, so a Features title click opens the feature's path. */}
      {selectedId && (
        <nav aria-label="Delivery" data-testid="delivery-breadcrumb" style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <button type="button" className="toolbar-btn" onClick={back} data-testid="delivery-breadcrumb-root">Delivery</button>
          <span aria-hidden="true">›</span>
          <span aria-current="page">{selectedId}</span>
          <button type="button" className="toolbar-btn" onClick={back} data-testid="delivery-all-cards">✕ All cards</button>
        </nav>
      )}
      {shownTab === FEATURES_TAB ? (
        <DeliveryFeatures window={observationWindow} onOpenPath={open} onReorder={handleReorder} />
      ) : ActiveTab ? (
        <ActiveTab {...props} />
      ) : (
        <DeliveryBoard window={observationWindow} elementId={selectedId} selectedId={selectedId ?? lastSelected} onOpenElement={open} />
      )}
    </div>
  );
}
