import { test } from "node:test";
import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import {
  buildHeaders,
  computeSignature,
  fetchStatus,
  hooksUrl,
  postJson,
  statusUrl,
} from "../src/transport.ts";

test("hooksUrl / statusUrl: trims trailing slashes and shapes the contract paths", () => {
  assert.equal(hooksUrl("http://127.0.0.1:8088"), "http://127.0.0.1:8088/hooks/breakpoint");
  assert.equal(hooksUrl("http://127.0.0.1:8088/"), "http://127.0.0.1:8088/hooks/breakpoint");
  assert.equal(statusUrl("http://127.0.0.1:8088", "SRC-BP-012"), "http://127.0.0.1:8088/hooks/breakpoint/SRC-BP-012/status");
});

test("buildHeaders: Content-Type + Bearer token, X-Signature only when given", () => {
  assert.deepEqual(buildHeaders("tok"), {
    "Content-Type": "application/json",
    Authorization: "Bearer tok",
  });
  assert.deepEqual(buildHeaders("tok", "sha256=abc"), {
    "Content-Type": "application/json",
    Authorization: "Bearer tok",
    "X-Signature": "sha256=abc",
  });
});

test("computeSignature: matches Node's own hmac-sha256 hex digest", async () => {
  const secret = "s3cr3t";
  const body = JSON.stringify({ a: 1 });
  const expected = "sha256=" + createHmac("sha256", secret).update(body).digest("hex");
  const actual = await computeSignature(secret, body);
  assert.equal(actual, expected);
});

test("computeSignature: undefined when no secret is configured", async () => {
  assert.equal(await computeSignature(undefined, "{}"), undefined);
});

test("computeSignature: skips silently when crypto.subtle is unavailable", async () => {
  const realCrypto = globalThis.crypto;
  // `globalThis.crypto` is a getter-only accessor in Node, so it must be
  // redefined (not assigned) to stand in for an environment without WebCrypto.
  Object.defineProperty(globalThis, "crypto", { value: { subtle: undefined }, configurable: true });
  try {
    const result = await computeSignature("secret", "{}");
    assert.equal(result, undefined);
  } finally {
    Object.defineProperty(globalThis, "crypto", { value: realCrypto, configurable: true });
  }
});

test("postJson: success path returns the parsed body", async () => {
  const realFetch = globalThis.fetch;
  globalThis.fetch = (async () =>
    new Response(JSON.stringify({ id: "SRC-BP-012", deep_links: {} }), { status: 201 })) as typeof fetch;
  try {
    const outcome = await postJson("http://x/hooks/breakpoint", {}, "{}");
    assert.equal(outcome.ok, true);
    assert.equal(outcome.status, 201);
    assert.equal(outcome.result?.id, "SRC-BP-012");
  } finally {
    globalThis.fetch = realFetch;
  }
});

test("postJson: network failure is reported, not thrown", async () => {
  const realFetch = globalThis.fetch;
  globalThis.fetch = (async () => {
    throw new TypeError("Failed to fetch");
  }) as typeof fetch;
  try {
    const outcome = await postJson("http://x/hooks/breakpoint", {}, "{}");
    assert.equal(outcome.ok, false);
    assert.equal(outcome.networkError, true);
  } finally {
    globalThis.fetch = realFetch;
  }
});

test("postJson: 4xx surfaces the server's error message, not a network error", async () => {
  const realFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify({ error: "missing captured_at" }), { status: 400 })) as typeof fetch;
  try {
    const outcome = await postJson("http://x/hooks/breakpoint", {}, "{}");
    assert.equal(outcome.ok, false);
    assert.equal(outcome.networkError, false);
    assert.equal(outcome.status, 400);
    assert.equal(outcome.error, "missing captured_at");
  } finally {
    globalThis.fetch = realFetch;
  }
});

test("fetchStatus: parses the status contract shape and sends a bearer token", async () => {
  const realFetch = globalThis.fetch;
  let seenAuth: string | null = null;
  globalThis.fetch = (async (_url: string, init?: RequestInit) => {
    seenAuth = (init?.headers as Record<string, string>)?.Authorization ?? null;
    return new Response(
      JSON.stringify({ id: "SRC-BP-012", dialogue_status: "captured", occurrences: 2, change_ids: [], closed: false }),
      { status: 200 },
    );
  }) as typeof fetch;
  try {
    const status = await fetchStatus("http://x", "tok", "SRC-BP-012");
    assert.equal(status.id, "SRC-BP-012");
    assert.equal(status.occurrences, 2);
    assert.equal(seenAuth, "Bearer tok");
  } finally {
    globalThis.fetch = realFetch;
  }
});

test("fetchStatus: throws with the server error on non-2xx", async () => {
  const realFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(JSON.stringify({ error: "not found" }), { status: 404 })) as typeof fetch;
  try {
    await assert.rejects(() => fetchStatus("http://x", "tok", "nope"), /not found/);
  } finally {
    globalThis.fetch = realFetch;
  }
});
