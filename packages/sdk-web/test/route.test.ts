import { test } from "node:test";
import assert from "node:assert/strict";
import { redactRouteQuery } from "../src/route.ts";

test("redactRouteQuery: redacts the value of a query param whose name matches the pattern", () => {
  assert.equal(redactRouteQuery("/orders?status=paid&token=abc"), "/orders?status=paid&token=[redacted]");
});

test("redactRouteQuery: leaves non-matching params untouched", () => {
  assert.equal(redactRouteQuery("/orders?status=paid&page=2"), "/orders?status=paid&page=2");
});

test("redactRouteQuery: a route with no query string is returned unchanged", () => {
  assert.equal(redactRouteQuery("/orders/42"), "/orders/42");
});

test("redactRouteQuery: a bare trailing '?' with no query is returned unchanged", () => {
  assert.equal(redactRouteQuery("/orders?"), "/orders?");
});

test("redactRouteQuery: repeated params are each redacted independently", () => {
  assert.equal(
    redactRouteQuery("/orders?token=abc&status=paid&token=def"),
    "/orders?token=[redacted]&status=paid&token=[redacted]",
  );
});

test("redactRouteQuery: the demo scenario reported by the coordinator", () => {
  assert.equal(
    redactRouteQuery("/?endpoint=http://127.0.0.1:18090&token=demo"),
    "/?endpoint=http://127.0.0.1:18090&token=[redacted]",
  );
});

test("redactRouteQuery: matching is case-insensitive (default pattern) and decodes the param name first", () => {
  assert.equal(redactRouteQuery("/x?Token=abc"), "/x?Token=[redacted]");
  assert.equal(redactRouteQuery("/x?api%2Dtoken=abc"), "/x?api%2Dtoken=[redacted]");
});

test("redactRouteQuery: a value-less param (no '=') is left as-is — nothing to redact", () => {
  assert.equal(redactRouteQuery("/x?token&status=paid"), "/x?token&status=paid");
});

test("redactRouteQuery: accepts a custom pattern", () => {
  assert.equal(redactRouteQuery("/x?foo=1&bar=2", /foo/), "/x?foo=[redacted]&bar=2");
});
