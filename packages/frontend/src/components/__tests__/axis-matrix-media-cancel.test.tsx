// @vitest-environment jsdom
/** @implements CON-079 — a held media cell commits on release over it and restores the columns on abort. */
import { createRoot } from "react-dom/client";
import { act } from "react";
import { expect, it, vi } from "vitest";

vi.mock("@/shell/ownerInboxSelector", () => ({ useOwnerInboxItems: () => ({ activeCount: undefined }) }));

import { AxisMatrix } from "../AxisMatrix";
import { registerSection } from "@/shell/registry";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

// the pointer "is over" whichever element is assigned here
let under: Element | null = null;
(document as { elementFromPoint: unknown }).elementFromPoint = () => under;

const fire = async (target: EventTarget, type: string, at = 1) =>
  act(async () => {
    target.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, clientX: at, clientY: at }));
  });

it("axis-matrix held media release or abort", async () => {
  registerSection({
    id: "spec",
    label: "Spec",
    order: 0,
    views: [
      { id: "trace", label: "Trace", tip: "t", component: () => null, timeAxis: "run", mediaAxis: "text" },
      { id: "graph", label: "Graph", tip: "g", component: () => null, timeAxis: "run", mediaAxis: "image" },
    ],
  } as never);
  const onChange = vi.fn();
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => root.render(<AxisMatrix value={"trace" as never} onChange={onChange} onOpenInbox={() => {}} />));
  const media = () => host.querySelector<HTMLElement>('[data-axis-column="2"][data-axis-id="image"]')!;
  const views = () =>
    Array.from(host.querySelectorAll<HTMLElement>('[data-axis-column="3"]')).map((el) => el.dataset.axisId);
  const arrows = () => host.querySelectorAll('[data-testid="axis-press-arrows"] path').length;
  const press = async () => {
    under = media();
    await fire(under, "pointerdown");
    expect(views()).toEqual(["graph"]);
    expect(arrows()).toBeGreaterThan(0);
  };
  expect(views()).toEqual(["trace"]);

  // release on the held cell: one commit, of that pair's view
  await press();
  await fire(window, "pointerup");
  await fire(media(), "click");
  expect(onChange).toHaveBeenCalledTimes(1);
  expect(onChange).toHaveBeenCalledWith("graph");
  onChange.mockClear();

  const releaseOutside = async () => {
    under = null;
    await fire(window, "pointerup");
  };
  const aborts: Record<string, () => Promise<void>> = {
    Escape: () => act(async () => void window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }))),
    pointercancel: () => fire(window, "pointercancel"),
    "release outside": releaseOutside,
    "move then release outside": async () => {
      under = null;
      await fire(window, "pointermove", 60);
      await releaseOutside();
    },
  };
  for (const [name, abort] of Object.entries(aborts)) {
    await press();
    await abort();
    expect(views(), name).toEqual(["trace"]);
    expect(host.querySelector('[data-testid="axis-press-arrows"]'), name).toBeNull();
    expect(onChange, name).not.toHaveBeenCalled();
  }
  await act(async () => root.unmount());
});
