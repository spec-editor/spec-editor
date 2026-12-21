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
 * @implements WID-165 — Burndown tab alongside Board for 14-day release burndown and Convergence KPI.
 * @implements WID-165.render_delivery_burndown
 * @implements CON-203
 * @implements CON-170 — the switch reads Features | Board | Burndown | Benchmark.
 * @implements CON-172 — a Features title click selects the feature; the breadcrumb shows its path on every tab.
 * @implements CON-173 — Features lists feature sources only; Bugs, Technical and Checks each have their own tab/filter, aligned with milestone filtering.
 * @implements CON-173.filter_delivery_sources
 * @implements COM-2118 — tabs a plugin registers for this view (Benchmark) sit next to the board.
 */
import { useCallback, useEffect, useState } from "react";
import type { ViewComponentProps } from "@/shell/types";
import { useViewTabs } from "@/shell/registry";
import { useSelection } from "@/shell/selection";
import { DeliveryBoard } from "./DeliveryBoard";
import { DeliveryBurndown } from "./DeliveryBurndown";
import { DeliveryFeatures } from "./DeliveryFeatures";
import { QUEUES_INCOMING_VIEW_ID } from "./QueuesIncomingPanel";
import { DELIVERY_SOURCE_KIND_TABS, type FeatureFilters } from "./featureRows";

const HISTORY_KEY = "deliverySelected";
const BOARD_TAB = "board";
const BURNDOWN_TAB = "burndown";

// @implements WID-165
// @implements WID-165.render_delivery_burndown
export function renderDeliveryBurndown(observationWindow: string) {
  return <DeliveryBurndown window={observationWindow} />;
}

// @implements CON-173
// @implements CON-173.filter_delivery_sources
// @implements WID-165
// @implements WID-165.render_delivery_burndown
// @implements WID-171
// @implements WID-171.render_queues_incoming_panel
export function DeliveryTabView(props: ViewComponentProps) {
  const { selectedId, onSelect, window: observationWindow } = props;
  const tabs = useViewTabs("delivery");
  const [tabId, setTabId] = useState(BOARD_TAB);
  const [sourceKind, setSourceKind] = useState<FeatureFilters["type"]>("feature");
  const [milestoneId, setMilestoneId] = useState<string>("");
  const sourceTab = DELIVERY_SOURCE_KIND_TABS.find((t) => t.id === tabId);
  const pluginTabs = tabs.filter((t) => t.id !== BURNDOWN_TAB && !DELIVERY_SOURCE_KIND_TABS.some((k) => k.id === t.id));
  const ActiveTab = pluginTabs.find((t) => t.id === tabId)?.component;
  const shownTab = sourceTab
    ? sourceTab.id
    : tabId === BURNDOWN_TAB
      ? BURNDOWN_TAB
      : ActiveTab
        ? tabId
        : BOARD_TAB;
  const { selectElement } = useSelection();
  const [lastSelected, setLastSelected] = useState<string | null>(selectedId);
  useEffect(() => {
    if (selectedId) setLastSelected(selectedId);
  }, [selectedId]);

  const selectTab = useCallback((id: string) => {
    setTabId(id);
    const kindTab = DELIVERY_SOURCE_KIND_TABS.find((t) => t.id === id);
    if (kindTab) setSourceKind(kindTab.kind);
  }, []);

  const handleSourceKindChange = useCallback((nextKind: FeatureFilters["type"]) => {
    setSourceKind(nextKind);
    const kindTab = DELIVERY_SOURCE_KIND_TABS.find((t) => t.kind === nextKind);
    if (kindTab) setTabId(kindTab.id);
  }, []);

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

  const [featuresTab, ...otherKindTabs] = DELIVERY_SOURCE_KIND_TABS;
  const tabList = [
    featuresTab,
    { id: BOARD_TAB, label: "Board", tip: "Where every element in flight is now, by lane." },
    { id: BURNDOWN_TAB, label: "Burndown", tip: "14-day release burndown and Convergence KPI from the journal." },
    ...pluginTabs,
    ...otherKindTabs,
  ];

  return (
    <div data-spec-id="WID-084" data-testid="view-delivery">
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, marginBottom: 8, flexWrap: "wrap" }}>
        <div role="tablist" aria-label="Delivery tabs" data-spec-id="CON-173" data-testid="delivery-tabs" style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
          {tabList.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={shownTab === t.id}
              className={`toolbar-btn${shownTab === t.id ? " active" : ""}`}
              title={t.tip}
              onClick={() => selectTab(t.id)}
              data-testid={`delivery-tab-${t.id}`}
            >
              {t.label}
            </button>
          ))}
        </div>
        <button
          type="button"
          className="toolbar-btn"
          title="Open the Queues & Incoming summary panel."
          onClick={() => props.setViewMode?.(QUEUES_INCOMING_VIEW_ID)}
          data-testid="delivery-open-queues-incoming"
        >
          Queues &amp; Incoming
        </button>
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
      {sourceTab ? (
        <DeliveryFeatures
          window={observationWindow}
          sourceKind={sourceKind}
          onSourceKindChange={handleSourceKindChange}
          milestoneId={milestoneId}
          onMilestoneChange={setMilestoneId}
          onOpenPath={open}
          onReorder={handleReorder}
        />
      ) : shownTab === BURNDOWN_TAB ? (
        renderDeliveryBurndown(observationWindow)
      ) : ActiveTab ? (
        <ActiveTab {...props} />
      ) : (
        <DeliveryBoard
          window={observationWindow}
          elementId={selectedId}
          selectedId={selectedId ?? lastSelected}
          milestoneId={milestoneId}
          onMilestoneChange={setMilestoneId}
          onOpenElement={open}
        />
      )}
    </div>
  );
}
