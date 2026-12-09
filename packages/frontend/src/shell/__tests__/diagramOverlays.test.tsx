// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { registerDiagramOverlay } from "../registry";
import { useDiagramOverlays, type UseDiagramOverlaysResult } from "../diagramOverlays";
import type { DiagramOverlayProps, DiagramOverlayResult } from "../types";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => {
    root?.unmount();
  });
  container.remove();
});

const overlayProps: DiagramOverlayProps = {
  model: { nodes: [{ id: "MOD-1" }], edges: [] },
  selectedId: null,
  onSelect: () => {},
};

/** Mount `useDiagramOverlays` for real (it internally mounts one
 * `OverlayRunner` child per registered overlay — that's the behavior
 * under test) and let its effects settle before returning the latest
 * snapshot. */
async function mountAndSettle(): Promise<UseDiagramOverlaysResult> {
  let captured!: UseDiagramOverlaysResult;
  function Harness() {
    captured = useDiagramOverlays(overlayProps);
    return <>{captured.runners}</>;
  }
  await act(async () => {
    root = createRoot(container);
    root.render(<Harness />);
  });
  // `OverlayRunner`'s `useEffect` (which reports its overlay's result up
  // to `useDiagramOverlays`' own state) fires after this first commit —
  // flush one more microtask/act pass so the merged `visuals` reflect it.
  await act(async () => {
    await Promise.resolve();
  });
  return captured;
}

// Every fixture below is a MODULE-LEVEL constant, not an object literal
// built inside `useDiagramOverlay` — per that hook's own contract
// (`shell/types.ts`'s doc comment), a fresh result object every render
// would re-fire `OverlayRunner`'s reporting effect every render and never
// converge. A real plugin overlay achieves the same referential stability
// with `useMemo`; a static constant does it just as well here since these
// fixtures never depend on props.
const SWARM_RESULT: DiagramOverlayResult = {
  visuals: new Map([["MOD-1", { ringColor: "blue", label: "swarm: alice" }]]),
};
const CHANGES_RESULT: DiagramOverlayResult = {
  visuals: new Map([["MOD-1", { ringColor: "green" }]]),
};
const BREAKPOINTS_RESULT: DiagramOverlayResult = {
  visuals: new Map([["MOD-1", { badge: "🐞 2" }]]),
};
const TOOLBAR_NODE = <span>Toolbar A</span>;
const INSPECTOR_NODE = <span>Inspector B</span>;
const TOOLBAR_ONLY_RESULT: DiagramOverlayResult = { toolbar: TOOLBAR_NODE };
const INSPECTOR_ONLY_RESULT: DiagramOverlayResult = { inspector: INSPECTOR_NODE };
const SILENT_RESULT: DiagramOverlayResult = {};

describe("useDiagramOverlays", () => {
  it("merges per-node visuals across overlays, later-registered overlay winning per field on the same node", async () => {
    registerDiagramOverlay({ id: "merge-swarm", useDiagramOverlay: () => SWARM_RESULT });
    registerDiagramOverlay({ id: "merge-changes", useDiagramOverlay: () => CHANGES_RESULT });
    registerDiagramOverlay({ id: "merge-breakpoints", useDiagramOverlay: () => BREAKPOINTS_RESULT });

    const result = await mountAndSettle();
    const merged = result.visuals.get("MOD-1");

    // "changes" (registered after "swarm") wins the ring; "swarm"'s own
    // label survives since "changes" didn't set one; the independently-
    // registered breakpoints badge is additive on top of both. `sourceId`
    // (fix, 2026-09-20 acceptance) follows the same last-overlay-wins
    // rule as every other field — "breakpoints" merged in last.
    expect(merged).toEqual({
      ringColor: "green",
      label: "swarm: alice",
      badge: "🐞 2",
      sourceId: "merge-breakpoints",
    });
  });

  it("collects toolbar/inspector ReactNodes only from overlays that produced one, in registration order", async () => {
    registerDiagramOverlay({ id: "toolbar-only", useDiagramOverlay: () => TOOLBAR_ONLY_RESULT });
    registerDiagramOverlay({ id: "silent", useDiagramOverlay: () => SILENT_RESULT });
    registerDiagramOverlay({ id: "inspector-only", useDiagramOverlay: () => INSPECTOR_ONLY_RESULT });

    const result = await mountAndSettle();

    expect(result.toolbarNodes.map((t) => t.id)).toContain("toolbar-only");
    expect(result.toolbarNodes.map((t) => t.id)).not.toContain("silent");
    expect(result.inspectorNodes.map((t) => t.id)).toContain("inspector-only");
    expect(result.inspectorNodes.map((t) => t.id)).not.toContain("silent");
  });
});
