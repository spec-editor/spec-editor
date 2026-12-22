import { test } from "node:test";
import assert from "node:assert/strict";
import {
  closestSpecElement,
  closestSpecId,
  resolveElementSpecId,
  resolveScreenSpecId,
} from "../src/spec-id.ts";
import type { ElementLike } from "../src/dom-types.ts";

function el(tag: string, specId?: string): ElementLike {
  const attrs: Record<string, string> = {};
  if (specId) attrs["data-spec-id"] = specId;
  return {
    tagName: tag,
    parentElement: null,
    getAttribute: (name: string) => attrs[name] ?? null,
  };
}

function chain(...nodes: ElementLike[]): ElementLike {
  for (let i = 1; i < nodes.length; i++) nodes[i].parentElement = nodes[i - 1];
  return nodes[nodes.length - 1];
}

test("closestSpecId: nearest annotated ancestor wins", () => {
  const cell = el("td", "WID-007");
  const row = el("tr");
  const table = el("table", "SCR-012");
  const leaf = chain(table, row, cell);
  assert.equal(closestSpecId(leaf), "WID-007");
});

test("closestSpecId: falls through to an ancestor when the element itself is bare", () => {
  const span = el("span");
  const widget = el("div", "WID-009");
  const leaf = chain(widget, span);
  assert.equal(closestSpecId(leaf), "WID-009");
});

// The select-mode highlight (WID-031: "hovering highlights the nearest
// element carrying data-spec-id and shows its element id") outlines the
// element this returns, not the raw node under the cursor.
test("closestSpecElement: returns the annotated ancestor itself, not just its id", () => {
  const span = el("span");
  const widget = el("div", "WID-009");
  const leaf = chain(widget, span);
  const found = closestSpecElement(leaf);
  assert.equal(found?.specId, "WID-009");
  assert.equal(found?.element, widget);
});

test("closestSpecElement: an annotated element resolves to itself", () => {
  const cell = el("td", "WID-007");
  const found = closestSpecElement(cell);
  assert.equal(found?.element, cell);
  assert.equal(found?.specId, "WID-007");
});

test("closestSpecElement: nothing annotated on the path -> null", () => {
  const leaf = chain(el("div"), el("span"));
  assert.equal(closestSpecElement(leaf), null);
});

test("resolveElementSpecId: uses the custom specId() hook when provided", () => {
  const span = el("span");
  const custom = () => "CTL-999";
  assert.equal(resolveElementSpecId(span, custom), "CTL-999");
});

test("resolveElementSpecId: falls back to closest annotated ancestor by default", () => {
  const widget = el("div", "WID-007");
  const span = el("span");
  const leaf = chain(widget, span);
  assert.equal(resolveElementSpecId(leaf), "WID-007");
});

test("resolveScreenSpecId rule 1: closest ancestor whose id starts with SCR-", () => {
  const screen = el("main", "SCR-012");
  const widget = el("div", "WID-007");
  const cell = el("td");
  const leaf = chain(screen, widget, cell);
  assert.equal(resolveScreenSpecId(leaf), "SCR-012");
});

test("resolveScreenSpecId rule 2: no SCR- ancestor -> topmost annotated ancestor wins", () => {
  const outer = el("div", "APP-ROOT");
  const widget = el("section", "WID-007");
  const cell = el("td");
  const leaf = chain(outer, widget, cell);
  assert.equal(resolveScreenSpecId(leaf), "APP-ROOT");
});

test("resolveScreenSpecId: no annotated ancestors -> null", () => {
  const a = el("div");
  const b = el("span");
  const leaf = chain(a, b);
  assert.equal(resolveScreenSpecId(leaf), null);
});
