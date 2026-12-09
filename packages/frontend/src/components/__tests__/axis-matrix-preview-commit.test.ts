/** @implements CON-079 — the live stroke preview along columns 1 and 2 never commits before the release. */
import { expect, it, vi } from "vitest";

import { createStroke, type StrokeCell } from "../axisMatrixStroke";

const setup = () => {
  const preview = vi.fn();
  const navigate = vi.fn();
  const stroke = createStroke({
    current: { time: "run", media: "text", view: "trace" },
    defaultView: (t, m) => `${t}-${m}-default`,
    navigate,
    preview,
  });
  return { stroke, preview, navigate };
};
const time = (id: string): StrokeCell => ({ column: 1, id });
const media = (id: string): StrokeCell => ({ column: 2, id });

it("axis-matrix preview commits only on release", () => {
  // time -> time previews (hovered time, current media)
  const t = setup();
  t.stroke.down(time("run"), 0, 0);
  t.stroke.move(20, 0, time("design"));
  expect(t.preview).toHaveBeenLastCalledWith({ time: "design", media: "text" });
  expect(t.navigate).not.toHaveBeenCalled();

  // media -> media previews (current time, hovered media)
  const m = setup();
  m.stroke.down(media("text"), 0, 0);
  m.stroke.move(20, 0, media("image"));
  expect(m.preview).toHaveBeenLastCalledWith({ time: "run", media: "image" });
  // the hovered media stays current on a following time cell, and the previewed pair on a view cell
  m.stroke.move(30, 0, time("design"));
  expect(m.preview).toHaveBeenLastCalledWith({ time: "design", media: "image" });
  m.stroke.move(40, 0, { column: 3, id: "atlas" });
  expect(m.preview).toHaveBeenLastCalledWith({ time: "design", media: "image", view: "atlas" });
  expect(m.navigate).not.toHaveBeenCalled();
  m.stroke.up({ column: 3, id: "atlas" });
  expect(m.navigate).toHaveBeenCalledTimes(1);
  expect(m.navigate).toHaveBeenCalledWith({ time: "design", media: "image", view: "atlas" });

  // release outside, Escape and cancel each restore without navigating
  const aborts: [string, (s: ReturnType<typeof setup>["stroke"]) => void][] = [
    ["release outside", (s) => void s.up(null)],
    ["Escape", (s) => s.key({ key: "Escape" })],
    ["cancel", (s) => s.cancel()],
  ];
  for (const [name, abort] of aborts) {
    for (const [from, to] of [[time("run"), time("design")], [media("text"), media("image")]]) {
      const a = setup();
      a.stroke.down(from, 0, 0);
      a.stroke.move(20, 0, to);
      abort(a.stroke);
      expect(a.preview, name).toHaveBeenLastCalledWith(null);
      a.stroke.up(to);
      expect(a.navigate, name).not.toHaveBeenCalled();
    }
  }

  // release over a cell navigates exactly once
  const r = setup();
  r.stroke.down(time("run"), 0, 0);
  r.stroke.move(20, 0, time("design"));
  r.stroke.up(time("design"));
  r.stroke.up(time("design"));
  expect(r.navigate).toHaveBeenCalledTimes(1);
  expect(r.navigate).toHaveBeenCalledWith({ time: "design", media: "text", view: "design-text-default" });
  expect(r.preview).toHaveBeenLastCalledWith(null);
});
