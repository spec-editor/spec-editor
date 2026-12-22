import { test } from "node:test";
import assert from "node:assert/strict";
import { redact, DEFAULT_REDACT_PATTERN } from "../src/redact.ts";

test("redact: drops keys matching the default pattern, case-insensitively", () => {
  const input = {
    entities: [{ type: "Order", id: "42" }],
    filters: { status: "paid" },
    form: { comment: "hello", password: "s3cret", Token: "abc", cardNumber: "4111" },
  };
  const out = redact(input) as typeof input;
  assert.deepEqual(out.filters, { status: "paid" });
  assert.deepEqual(out.form, { comment: "hello" });
  assert.deepEqual(out.entities, [{ type: "Order", id: "42" }]);
});

test("redact: recurses into nested objects", () => {
  const input = { form: { nested: { secret: "x", ok: "y" } } };
  const out = redact(input) as typeof input;
  assert.deepEqual(out.form, { nested: { ok: "y" } });
});

test("redact: recurses into arrays", () => {
  const input = { list: [{ token: "t" }, { keep: "k" }] };
  const out = redact(input) as { list: Array<Record<string, unknown>> };
  assert.deepEqual(out.list, [{}, { keep: "k" }]);
});

test("redact: does not mutate the original object", () => {
  const input = { form: { password: "s3cret" } };
  redact(input);
  assert.deepEqual(input, { form: { password: "s3cret" } });
});

test("redact: accepts a custom pattern", () => {
  const input = { form: { foo: "1", bar: "2" } };
  const out = redact(input, /foo/) as typeof input;
  assert.deepEqual(out.form, { bar: "2" });
});

test("DEFAULT_REDACT_PATTERN covers the documented field names", () => {
  for (const key of ["password", "passwd", "token", "secret", "cvv", "card", "iban", "ssn", "PASSWORD"]) {
    assert.ok(DEFAULT_REDACT_PATTERN.test(key), `expected ${key} to match`);
  }
  assert.ok(!DEFAULT_REDACT_PATTERN.test("comment"));
});
