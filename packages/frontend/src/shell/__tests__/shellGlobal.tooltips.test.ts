// @vitest-environment jsdom
/**
 * TC-CR-063 — the tooltip seam plugins see.
 *
 * the plugin's sidebar trees can't import `components/TruncatedLabel` at build
 * time; they get it from `window.__specEditor.ui` (see that package's
 * `components/TruncatedLabel.tsx` bridge shim). This file pins that
 * handover down so the two sides can't drift apart: the object the shell
 * publishes must be the SAME component its own tree uses, and the
 * advertised delay/attribute must be the SAME constants the single
 * `TooltipLayer` runs on — not a second, parallel tooltip mechanism.
 */
import { describe, expect, it } from "vitest";
import { TOOLTIP_ATTR, TOOLTIP_DELAY_MS } from "@/components/Tooltip";
import { TruncatedLabel } from "@/components/TruncatedLabel";
import { installShellGlobal } from "../shellGlobal";

describe("shell global — tooltip primitive", () => {
  it("publishes the shell's own TruncatedLabel, not a copy", () => {
    expect(installShellGlobal().ui.TruncatedLabel).toBe(TruncatedLabel);
  });

  it("advertises the layer's own attribute and standard delay", () => {
    expect(installShellGlobal().ui.tooltips).toEqual({
      attr: TOOLTIP_ATTR,
      delayMs: TOOLTIP_DELAY_MS,
    });
  });
});
