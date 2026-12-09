"use client";

/**
 * shell/diagramOverlays.tsx — mounts every registered `DiagramOverlay`
 * (Trace Map's Swarm/Changes and any other plugin-provided overlay) without
 * the shell (or `views/TraceMapView.tsx`) knowing anything about what
 * they compute.
 *
 * Each overlay's `useDiagramOverlay` hook is called by its own
 * `OverlayRunner` instance — a real function component — so calling a
 * *different number* of hooks across renders (which the registered-overlay
 * list, appended to asynchronously as plugin bundles load, would otherwise
 * cause at the `TraceMapView` level) never happens: `TraceMapView` itself
 * calls exactly one hook, `useDiagramOverlays`, every render; the variable
 * number of `DiagramOverlay.useDiagramOverlay` calls are safely isolated
 * one per `OverlayRunner` component instance (each a proper function
 * component calling exactly one hook of its own, unconditionally).
 */
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { useRegisteredDiagramOverlays } from "./registry";
import type { DiagramOverlay, DiagramOverlayProps, DiagramOverlayResult, OverlayVisual } from "./types";

function OverlayRunner({
  overlay,
  overlayProps,
  onResult,
}: {
  overlay: DiagramOverlay;
  overlayProps: DiagramOverlayProps;
  onResult: (id: string, result: DiagramOverlayResult) => void;
}) {
  const result = overlay.useDiagramOverlay(overlayProps);
  useEffect(() => {
    onResult(overlay.id, result);
  }, [overlay.id, result, onResult]);
  return null;
}

export interface UseDiagramOverlaysResult {
  /** Registered overlay descriptors, in registration order — a plugin's own
   * modules decide their toggle button's label/content via `toolbar`. */
  overlays: DiagramOverlay[];
  /** Invisible — render this once, anywhere, alongside the Trace Map's
   * own JSX (it mounts one `OverlayRunner` per registered overlay). */
  runners: ReactNode;
  /** Per-node visuals, merged across every overlay's `visuals` (later-
   * registered overlays win per-field on a given node) — feed straight
   * into `GraphCanvas`'s `overlays` prop. */
  visuals: Map<string, OverlayVisual>;
  /** `{overlay id, node}` pairs with non-empty `toolbar` output, in
   * registration order. */
  toolbarNodes: Array<{ id: string; node: ReactNode }>;
  /** Same as `toolbarNodes`, for `inspector` output. */
  inspectorNodes: Array<{ id: string; node: ReactNode }>;
}

export function useDiagramOverlays(overlayProps: DiagramOverlayProps): UseDiagramOverlaysResult {
  const overlays = useRegisteredDiagramOverlays();
  const [resultsById, setResultsById] = useState<Record<string, DiagramOverlayResult>>({});

  const handleResult = useCallback((id: string, result: DiagramOverlayResult) => {
    setResultsById((prev) => (prev[id] === result ? prev : { ...prev, [id]: result }));
  }, []);

  const runners = overlays.map((o) => (
    <OverlayRunner key={o.id} overlay={o} overlayProps={overlayProps} onResult={handleResult} />
  ));

  const visuals = useMemo(() => {
    const merged = new Map<string, OverlayVisual>();
    for (const o of overlays) {
      const v = resultsById[o.id]?.visuals;
      if (!v) continue;
      for (const [nodeId, visual] of v) {
        // Fix (view-registration race acceptance, 2026-09-20): tag the
        // merged visual with which overlay most recently touched it —
        // `sourceId` (see `shell/types.ts`'s `OverlayVisual` doc comment)
        // is what lets `GraphCanvas` reflect back a
        // `graph-node-card--{sourceId}` marker class for overlay-specific
        // targeting, without the canvas itself knowing what any overlay
        // is. An overlay MAY report its own, more specific `sourceId`
        // (e.g. the "changes" overlay tags its "code" decoration variant
        // as `sourceId: "code"`, distinct from its own `"changes"` id) —
        // only fall back to the overlay's own `o.id` when it didn't.
        merged.set(nodeId, { ...merged.get(nodeId), ...visual, sourceId: visual.sourceId ?? o.id });
      }
    }
    return merged;
  }, [overlays, resultsById]);

  const toolbarNodes = useMemo(
    () =>
      overlays
        .map((o) => ({ id: o.id, node: resultsById[o.id]?.toolbar }))
        .filter((e): e is { id: string; node: ReactNode } => !!e.node),
    [overlays, resultsById],
  );
  const inspectorNodes = useMemo(
    () =>
      overlays
        .map((o) => ({ id: o.id, node: resultsById[o.id]?.inspector }))
        .filter((e): e is { id: string; node: ReactNode } => !!e.node),
    [overlays, resultsById],
  );

  return { overlays, runners, visuals, toolbarNodes, inspectorNodes };
}

export type { DiagramOverlay, DiagramOverlayProps, DiagramOverlayResult, OverlayVisual };
