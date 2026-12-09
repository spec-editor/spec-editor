/** @implements COM-2080 */
"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { settleDiagramView } = require("../diagramView");
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// The lifecycle depends on DOM mutation notifications, with no polling API.
function dom() {
  const observers = [];
  const messages = [];
  const doc = {
    documentElement: area(), body: area(), area: null, center: null,
    querySelector(selector) { return selector === ".diagram-area" ? this.area : this.center; },
    createElement() {
      return { style: {},
        remove() { if (this.parent) this.parent.children = this.parent.children.filter((child) => child !== this); },
        setAttribute(name, value) { this[name] = value; },
      };
    },
    defaultView: { MutationObserver: class {
      constructor(callback) { this.callback = callback; observers.push(this); }
      observe(target) { this.target = target; }
      disconnect() { this.target = null; }
    } },
  };
  function area() {
    return { dataset: {}, style: {}, svg: null, error: null, elementCard: null, children: [], reads: 0, viewId: "diagram",
      getAttribute() { return this.viewId; },
      querySelector(selector) {
        this.reads++;
        return selector === ".element-card" ? this.elementCard : selector.startsWith("svg") ? this.svg : this.error;
      },
      querySelectorAll() { return this.svg ? [this.svg] : []; },
      appendChild(node) { node.parent = this; this.children.push(node); },
    };
  }
  function mutate() {
    for (const o of observers) if (o.target === doc.documentElement || (doc.area && o.target === doc.area)) o.callback();
  }
  return { doc, messages, observers, area, mutate,
    start: () => settleDiagramView(doc, (message) => messages.push(message), { deadlineMs: 20 }) };
}

test("settle_diagram_view sends readiness once and stops checking after drawing", async () => {
  const h = dom();
  h.doc.area = h.area();
  const lifecycle = h.start();
  try {
    h.doc.area.svg = {};
    h.mutate();
    assert.equal(h.doc.area.dataset.diagramState, "drawn");
    const reads = h.doc.area.reads;
    h.mutate();
    await pause(35);
    assert.equal(h.doc.area.reads, reads);
    assert.deepEqual(h.messages, [{ type: "diagramReady", svgCount: 1 }]);
    assert.equal(h.doc.area.children.length, 0);
    assert.equal(h.observers.filter((o) => o.target === h.doc.area).length, 0);
  } finally { lifecycle.dispose(); }
});

test("settle_diagram_view shows the empty state by its deadline when nothing is selected and stops checking even if SVG arrives late", async () => {
  const h = dom();
  h.doc.area = h.area();
  const lifecycle = h.start();
  try {
    await pause(35);
    assert.equal(h.doc.area.dataset.diagramState, "empty");
    assert.equal(h.doc.area.children.length, 1);
    assert.equal(h.doc.area.children[0].role, "status");
    assert.match(h.doc.area.children[0].textContent, /Select an element or part/);
    assert.doesNotMatch(h.doc.area.children[0].textContent, /error/i);
    const reads = h.doc.area.reads;
    h.doc.area.svg = {};
    h.mutate();
    await pause(30);
    assert.equal(h.doc.area.reads, reads);
    assert.equal(h.messages.length, 1);
    assert.equal(h.messages[0].type, "diagramEmpty");
  } finally { lifecycle.dispose(); }
});

test("settle_diagram_view handles an explicit render error immediately and gives a later visit its own deadline", async () => {
  const h = dom();
  h.doc.area = h.area();
  h.doc.area.error = { textContent: "Renderer unavailable" };
  const lifecycle = h.start();
  try {
    assert.equal(h.doc.area.dataset.diagramState, "error");
    assert.match(h.messages[0].message, /Renderer unavailable/);
    h.doc.area = null;
    h.mutate();
    await pause(30);
    h.doc.area = h.area();
    h.mutate();
    assert.equal(h.doc.area.dataset.diagramState, "pending");
    h.doc.area.svg = {};
    h.mutate();
    assert.equal(h.doc.area.dataset.diagramState, "drawn");
    assert.equal(h.messages.length, 2);
  } finally { lifecycle.dispose(); }
});

test("settle_diagram_view adds no errors to other menu sections and disposal cancels a pending diagram", async () => {
  const h = dom();
  const lifecycle = h.start();
  h.doc.center = h.area();
  h.doc.center.viewId = "inbox";
  h.mutate();
  await pause(30);
  assert.deepEqual(h.messages, []);
  h.doc.area = h.area(); h.mutate();
  lifecycle.dispose();
  await pause(30);
  assert.deepEqual(h.messages, []);
  assert.ok(h.observers.every((o) => !o.target));
});

test("settle_diagram_view bounds startup even when the frontend never mounts a drawing area", async () => {
  const h = dom();
  const lifecycle = h.start();
  try {
    await pause(35);
    assert.equal(h.doc.documentElement.dataset.diagramState, "error");
    assert.equal(h.doc.body.children.length, 1);
    assert.match(h.doc.body.children[0].textContent, /Diagram error:/);
    h.mutate();
    await pause(30);
    assert.equal(h.messages.length, 1);
    assert.equal(h.doc.body.children.length, 1);
  } finally { lifecycle.dispose(); }
});

test("settle_diagram_view bounds a selected diagram without an area and cancels its deadline on navigation", async () => {
  const h = dom();
  h.doc.center = h.area();
  const lifecycle = h.start();
  try {
    await pause(35);
    assert.equal(h.doc.center.dataset.diagramState, "error");
    assert.equal(h.doc.center.children.length, 1);
    h.doc.center.viewId = "inbox";
    h.mutate();
    assert.equal(h.doc.center.children.length, 0, "leaving the diagram removes its terminal error");
    h.doc.center.viewId = "diagram";
    h.mutate();
    assert.equal(h.doc.center.dataset.diagramState, "pending");
    h.doc.center.viewId = "inbox";
    h.mutate();
    await pause(35);
    assert.equal(h.messages.length, 1);
  } finally { lifecycle.dispose(); }
});

test("settle_diagram_view leaves the diagram section's element text card visible", async () => {
  const h = dom();
  h.doc.center = h.area();
  const lifecycle = h.start();
  try {
    h.doc.center.elementCard = {};
    h.mutate();
    await pause(35);
    assert.deepEqual(h.messages, []);
    assert.equal(h.doc.center.children.length, 0);
    assert.equal(h.doc.center.dataset.diagramState, undefined);
  } finally { lifecycle.dispose(); }
});
