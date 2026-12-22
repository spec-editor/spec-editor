import { test } from "node:test";
import assert from "node:assert/strict";
import { buildPayload } from "../src/payload.ts";
import type { ElementLike } from "../src/dom-types.ts";

function fakeCell(): ElementLike {
  const attrs: Record<string, string> = {};
  const main: ElementLike = {
    tagName: "main",
    parentElement: null,
    getAttribute: (n) => (n === "data-spec-id" ? "SCR-012" : null),
  };
  const table: ElementLike = {
    tagName: "table",
    className: "orders",
    parentElement: main,
    getAttribute: (n) => (n === "data-spec-id" ? "WID-007" : null),
  };
  const tr: ElementLike = { tagName: "tr", parentElement: table, getAttribute: () => null };
  const td: ElementLike = {
    tagName: "td",
    parentElement: tr,
    textContent: "  Total: 1,200 RUB  ",
    innerText: "Total: 1,200 RUB",
    getAttribute: (n) => attrs[n] ?? null,
    getBoundingClientRect: () => ({ x: 10.4, y: 19.9, width: 100.2, height: 30 }),
  };
  table.children = [tr];
  tr.children = [td];
  return td;
}

test("buildPayload: assembles the full contract shape from a fake DOM element", () => {
  const element = fakeCell();
  const payload = buildPayload({
    app: "orders-web",
    version: "2.3.1",
    commit: "abc123",
    environment: "ENV-prod",
    reporter: "dmitry",
    sessionId: "s-20260919-1",
    capturedAt: "2026-09-19T12:00:00Z",
    route: "/orders/42",
    title: "Order #42",
    element,
    state: {
      entities: [{ type: "Order", id: "42" }],
      filters: { status: "paid" },
      form: { comment: "note", password: "hunter2" },
    },
    screenshot: "data:image/png;base64,AAA",
    note: "The total ignores the discount",
  });

  assert.equal(payload.schema, "spec-editor/breakpoint-capture/v1");
  assert.equal(payload.app, "orders-web");
  assert.equal(payload.version, "2.3.1");
  assert.equal(payload.commit, "abc123");
  assert.equal(payload.environment, "ENV-prod");
  assert.equal(payload.reporter, "dmitry");
  assert.equal(payload.session_id, "s-20260919-1");
  assert.equal(payload.captured_at, "2026-09-19T12:00:00Z");

  assert.equal(payload.screen.route, "/orders/42");
  assert.equal(payload.screen.title, "Order #42");
  assert.equal(payload.screen.spec_id, "SCR-012");

  assert.equal(payload.element.spec_id, "WID-007");
  assert.equal(payload.element.path, "main > table.orders > tr > td");
  assert.equal(payload.element.role, "td");
  assert.equal(payload.element.text, "Total: 1,200 RUB");
  assert.deepEqual(payload.element.bounds, { x: 10, y: 20, w: 100, h: 30 });

  assert.deepEqual(payload.state?.form, { comment: "note" }); // password redacted
  assert.deepEqual(payload.state?.filters, { status: "paid" });
  assert.deepEqual(payload.state?.entities, [{ type: "Order", id: "42" }]);

  assert.equal(payload.screenshot, "data:image/png;base64,AAA");
  assert.equal(payload.note, "The total ignores the discount");
});

test("buildPayload: omits note/screenshot/state when not provided", () => {
  const element = fakeCell();
  const payload = buildPayload({
    app: "orders-web",
    sessionId: "s-1",
    capturedAt: "2026-09-19T12:00:00Z",
    route: "/orders/42",
    title: "Order #42",
    element,
  });
  assert.equal(payload.note, undefined);
  assert.equal(payload.screenshot, undefined);
  assert.equal(payload.state, undefined);
  assert.equal(payload.version, undefined);
});

test("buildPayload: an empty note is not sent", () => {
  const element = fakeCell();
  const payload = buildPayload({
    app: "orders-web",
    sessionId: "s-1",
    capturedAt: "2026-09-19T12:00:00Z",
    route: "/orders/42",
    title: "Order #42",
    element,
    note: "",
  });
  assert.equal(payload.note, undefined);
});

test("buildPayload: redacts sensitive query params in screen.route (same pattern as state)", () => {
  const element = fakeCell();
  const payload = buildPayload({
    app: "orders-web",
    sessionId: "s-1",
    capturedAt: "2026-09-19T12:00:00Z",
    route: "/?endpoint=http://127.0.0.1:18090&token=demo",
    title: "Orders",
    element,
  });
  assert.equal(payload.screen.route, "/?endpoint=http://127.0.0.1:18090&token=[redacted]");
});

test("buildPayload: honors a custom specId() hook for the element", () => {
  const element = fakeCell();
  const payload = buildPayload({
    app: "orders-web",
    sessionId: "s-1",
    capturedAt: "2026-09-19T12:00:00Z",
    route: "/orders/42",
    title: "Order #42",
    element,
    specIdFn: () => "CTL-321",
  });
  assert.equal(payload.element.spec_id, "CTL-321");
});

test("buildPayload: required fields are always present (schema, app, screen.route, element.path, captured_at)", () => {
  const element = fakeCell();
  const payload = buildPayload({
    app: "orders-web",
    sessionId: "s-1",
    capturedAt: "2026-09-19T12:00:00Z",
    route: "/orders/42",
    title: "",
    element,
  });
  assert.ok(payload.schema);
  assert.ok(payload.app);
  assert.ok(payload.screen.route);
  assert.ok(payload.element.path);
  assert.ok(payload.captured_at);
});
