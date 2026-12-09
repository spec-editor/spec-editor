// @vitest-environment jsdom
/** @implements CON-142 — the selection connector is hidden while a gesture is held. */
import { createRoot } from "react-dom/client";
import { act } from "react";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/shell/ownerInboxSelector", () => ({ useOwnerInboxItems: () => ({ activeCount: undefined }) }));

import { AxisMatrix } from "../AxisMatrix";
import { registerSection } from "@/shell/registry";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let under: Element | null = null;
(document as { elementFromPoint: unknown }).elementFromPoint = () => under;

const fire = async (target: EventTarget, type: string) =>
  act(async () => {
    target.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, clientX: 1, clientY: 1 }));
  });

describe("axis-matrix hides selection connectors while held", () => {
  it("only the new arrows show during the gesture; the connector returns after Escape or release outside", async () => {
    registerSection({
      id: "spec",
      label: "Spec",
      order: 0,
      views: [
        { id: "diagram", label: "Diagram", tip: "d", component: () => null, timeAxis: "design", mediaAxis: "text" },
        { id: "trace", label: "Trace", tip: "t", component: () => null, timeAxis: "run", mediaAxis: "text" },
      ],
    } as never);
    const c = document.createElement("div");
    document.body.appendChild(c);
    await act(async () => createRoot(c).render(<AxisMatrix value="diagram" onChange={() => {}} onOpenInbox={() => {}} />));
    const connector = () => c.querySelector('[data-testid="axis-connector"]');
    const arrows = () => c.querySelectorAll('[data-testid="axis-press-arrows"] path[marker-end]').length;
    expect(connector()).not.toBeNull();

    under = c.querySelector('[data-axis-column="1"][data-axis-id="run"]');
    await fire(under!, "pointerdown");
    expect(connector()).toBeNull();
    expect(arrows()).toBeGreaterThan(0);
    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    expect(connector()).not.toBeNull();

    await fire(under!, "pointerdown");
    expect(connector()).toBeNull();
    under = null;
    await fire(window, "pointerup");
    expect(connector()).not.toBeNull();
  });
});
