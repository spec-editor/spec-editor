"use client";

import { createContext, useContext, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useResizable } from "./useResizable";

const PanelTarget = createContext<HTMLDivElement | null>(null);

/** The docking target is a sibling of the main view, with no reserved column. */
export function RightDetailPanelProvider({ children }: { children: ReactNode }) {
  const [target, setTarget] = useState<HTMLDivElement | null>(null);
  return (
    <PanelTarget.Provider value={target}>
      {children}
      <div ref={setTarget} style={{ display: "contents" }} data-testid="right-detail-panel-host" />
    </PanelTarget.Provider>
  );
}

/** @implements REQ-187 @implements REQ-212 @implements WID-109 @implements CON-106 @implements CON-107 */
export function RightDetailPanel({ children, minMainWidth = 0 }: { children: ReactNode; minMainWidth?: number }) {
  const target = useContext(PanelTarget);
  if (!target) return null;
  return createPortal(<DockedPanel target={target} minMainWidth={minMainWidth}>{children}</DockedPanel>, target);
}

/** @implements CON-107 — shared bounds for drag, keyboard and restored widths. */
function DockedPanel({ children, target, minMainWidth }: { children: ReactNode; target: HTMLElement; minMainWidth: number }) {
  const resize = useResizable({
    storageKey: "specEditor.panelRightWidth",
    defaultWidth: 320,
    min: 280,
    max: () => Math.max(280, Math.min(
      Math.floor(window.innerWidth * 0.6),
      (target.parentElement?.clientWidth ?? window.innerWidth) - minMainWidth,
    )),
    boundsElement: target.parentElement,
    grow: "left",
  });
  return (
    <div className="panel-right" data-spec-id="CON-107" style={{ width: resize.width }}>
      <div
        className={`panel-resizer${resize.isDragging ? " panel-resizer--active" : ""}`}
        {...resize.handleProps}
        data-testid="panel-right-resizer"
        data-tip="Drag to resize · double-click to reset"
      />
      {children}
    </div>
  );
}
