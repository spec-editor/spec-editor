"use client";

/**
 * The one quiet line under the right panel's element card on Design × Graph and
 * Design × Dynamic: shown only when `element_view` answers `available: false`.
 * Text from the presentation catalog; no buttons, no would-show sentence, no
 * list of views with data. It reads the answer without mounting the view card.
 *
 * @implements CON-126
 */
import { useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { uiText } from "@/config/uiPresentation";

export function ElementViewQuietLine({ elementId, media }: { elementId: string; media: "image" | "dynamic" }) {
  const mcp = useMcp();
  const [unavailable, setUnavailable] = useState(false);
  useEffect(() => {
    let live = true;
    setUnavailable(false);
    mcp
      .callToolJson<{ available?: boolean }>("element_view", {
        element_id: elementId,
        time: "design-time",
        media,
        window: "24h",
      })
      .then((r) => live && setUnavailable(r?.available === false))
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [mcp, elementId, media]);
  if (!unavailable) return null;
  return (
    <p className="muted" data-spec-id="CON-126" data-testid="element-view-quiet-line">
      {uiText(media === "image" ? "noImageViewLine" : "noDynamicViewLine")}
    </p>
  );
}
