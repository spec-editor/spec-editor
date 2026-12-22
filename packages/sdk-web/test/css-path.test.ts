import { test } from "node:test";
import assert from "node:assert/strict";
import { buildCssPath } from "../src/css-path.ts";
import type { ElementLike } from "../src/dom-types.ts";

/** Builds a tiny fake DOM tree from a list of (tag, className?, id?) triples,
 * each parented in the next one, and returns the leaf node plus wires up
 * `children` on each level so sibling-based `:nth-child` logic can run. */
function el(tag: string, opts: { className?: string; id?: string } = {}): ElementLike {
  return {
    tagName: tag,
    className: opts.className ?? "",
    id: opts.id ?? "",
    parentElement: null,
    children: [],
    getAttribute: () => null,
  };
}

function attach(parent: ElementLike, ...kids: ElementLike[]): void {
  parent.children = kids;
  for (const k of kids) k.parentElement = parent;
}

test("css-path: matches the contract example (main > table.orders > tr:nth-child(3) > td:nth-child(5))", () => {
  const main = el("main");
  const table = el("table", { className: "orders" });
  const tr1 = el("tr");
  const tr2 = el("tr");
  const tr3 = el("tr");
  const tds = [el("td"), el("td"), el("td"), el("td"), el("td")];

  attach(main, table);
  attach(table, tr1, tr2, tr3);
  attach(tr3, ...tds);

  const target = tds[4]; // 5th td
  const path = buildCssPath(target);
  assert.equal(path, "main > table.orders > tr:nth-child(3) > td:nth-child(5)");
});

test("css-path: stops climbing once an id is reached", () => {
  const root = el("div", { id: "app" });
  const section = el("section");
  attach(root, section);

  const path = buildCssPath(section);
  assert.equal(path, "div#app > section");
});

test("css-path: caps classes at 2", () => {
  const div = el("div", { className: "a b c d" });
  const path = buildCssPath(div);
  assert.equal(path, "div.a.b");
});

test("css-path: no nth-child when the tag is unique among siblings", () => {
  const body = el("body");
  const header = el("header");
  const main = el("main");
  const footer = el("footer");
  attach(body, header, main, footer);

  assert.equal(buildCssPath(main), "body > main");
});

test("css-path: caps total depth at maxLevels (default 12)", () => {
  const leaf = el("div0");
  let node = leaf;
  for (let i = 1; i < 20; i++) {
    const parent = el(`div${i}`);
    attach(parent, node);
    node = parent;
  }
  const path = buildCssPath(leaf);
  assert.equal(path.split(" > ").length, 12);
  assert.ok(path.endsWith("div0"), "path should still end at the clicked leaf");
});
