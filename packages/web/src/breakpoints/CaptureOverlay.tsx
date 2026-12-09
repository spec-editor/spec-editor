import { useEffect, useState } from "react";

interface Highlight {
  id: string;
  rect: DOMRect;
}

/** Nearest ancestor (or self) carrying `data-spec-id` (REQ-006), or null. */
export function nearestSpecElement(target: EventTarget | null): HTMLElement | null {
  if (!(target instanceof Element)) return null;
  return target.closest<HTMLElement>("[data-spec-id]");
}

/**
 * Capture-mode overlay: highlights the nearest `data-spec-id` ancestor under the
 * pointer and shows its element id; Esc exits without sending anything.
 * The overlay itself ignores pointer events so hovering reaches the page below.
 *
 * @implements WID-031
 */
export function CaptureOverlay({ onExit }: { onExit: () => void }) {
  const [highlight, setHighlight] = useState<Highlight | null>(null);

  useEffect(() => {
    const onOver = (e: MouseEvent) => {
      const el = nearestSpecElement(e.target);
      setHighlight(el ? { id: el.dataset.specId ?? "", rect: el.getBoundingClientRect() } : null);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.preventDefault();
      onExit();
    };
    document.addEventListener("mouseover", onOver, true);
    window.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mouseover", onOver, true);
      window.removeEventListener("keydown", onKey);
    };
  }, [onExit]);

  return (
    <div data-breakpoint-overlay="" style={{ position: "fixed", inset: 0, pointerEvents: "none", zIndex: 10000 }}>
      {highlight && (
        <div
          data-breakpoint-highlight=""
          style={{
            position: "fixed",
            top: highlight.rect.top,
            left: highlight.rect.left,
            width: highlight.rect.width,
            height: highlight.rect.height,
            outline: "2px solid #e5484d",
            background: "rgba(229, 72, 77, 0.08)",
          }}
        >
          <span style={{ position: "absolute", top: 0, left: 0, background: "#e5484d", color: "#fff", fontSize: 11, padding: "0 4px" }}>
            {highlight.id}
          </span>
        </div>
      )}
    </div>
  );
}
