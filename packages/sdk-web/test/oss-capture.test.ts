// @implements COM-3201
import test from "node:test";
import assert from "node:assert/strict";
import { JSDOM } from "jsdom";
import { init, type BreakpointPayload } from "../src/index.ts";
import { DISCLOSURE_STORAGE_KEY } from "../src/sdk.ts";

function installDom(url = "https://app.example.test/dashboard") {
  const dom = new JSDOM("<!doctype html><html><body><button id='save' data-spec-id='WID-010'>Save</button></body></html>", {
    url,
  });
  const prevWindow = (globalThis as Record<string, unknown>).window;
  const prevDocument = (globalThis as Record<string, unknown>).document;
  const prevNode = (globalThis as Record<string, unknown>).Node;
  const prevElement = (globalThis as Record<string, unknown>).Element;
  const prevHTMLElement = (globalThis as Record<string, unknown>).HTMLElement;
  const prevFetch = globalThis.fetch;

  (globalThis as Record<string, unknown>).window = dom.window;
  (globalThis as Record<string, unknown>).document = dom.window.document;
  (globalThis as Record<string, unknown>).Node = dom.window.Node;
  (globalThis as Record<string, unknown>).Element = dom.window.Element;
  (globalThis as Record<string, unknown>).HTMLElement = dom.window.HTMLElement;

  return {
    dom,
    restore() {
      (globalThis as Record<string, unknown>).window = prevWindow;
      (globalThis as Record<string, unknown>).document = prevDocument;
      (globalThis as Record<string, unknown>).Node = prevNode;
      (globalThis as Record<string, unknown>).Element = prevElement;
      (globalThis as Record<string, unknown>).HTMLElement = prevHTMLElement;
      globalThis.fetch = prevFetch;
      dom.window.close();
    },
  };
}

test("OSS local capture mode captures without endpoint, token, or network requests", async () => {
  const env = installDom();
  let fetchCalled = false;
  globalThis.fetch = (async () => {
    fetchCalled = true;
    throw new Error("network must not be called in local capture mode");
  }) as unknown as typeof fetch;

  try {
    env.dom.window.localStorage.setItem(DISCLOSURE_STORAGE_KEY, "local");
    const captured: BreakpointPayload[] = [];
    const sdk = init({
      captureMode: "local",
      app: "oss-demo",
      onLocalCapture(payload) {
        captured.push(payload);
        return { id: "local-test-1", deep_links: {} };
      },
    });

    const btn = env.dom.window.document.getElementById("save")!;
    const result = await sdk.capture(btn, "Button alignment issue");
    sdk.destroy();

    assert.equal(fetchCalled, false);
    assert.equal(result?.id, "local-test-1");
    assert.equal(captured.length, 1);
    assert.equal(captured[0].app, "oss-demo");
    assert.equal(captured[0].element.spec_id, "WID-010");
    assert.equal(captured[0].note, "Button alignment issue");
  } finally {
    env.restore();
  }
});

test("OSS webhook capture mode posts payload to endpoint without requiring a token", async () => {
  const env = installDom();
  const requests: Array<{ url: string; headers: Record<string, string>; body: BreakpointPayload }> = [];
  globalThis.fetch = (async (input: string | URL | Request, initReq?: RequestInit) => {
    requests.push({
      url: String(input),
      headers: (initReq?.headers ?? {}) as Record<string, string>,
      body: JSON.parse(String(initReq?.body ?? "{}")) as BreakpointPayload,
    });
    return new Response(JSON.stringify({ id: "wh-1", deep_links: {} }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  }) as unknown as typeof fetch;

  try {
    const endpoint = "https://webhook.example.test";
    env.dom.window.localStorage.setItem(DISCLOSURE_STORAGE_KEY, `${endpoint}/hooks/breakpoint`);
    const sdk = init({
      captureMode: "webhook",
      endpoint,
      app: "oss-demo",
    });

    const btn = env.dom.window.document.getElementById("save")!;
    const result = await sdk.capture(btn, "Webhook feedback note");
    sdk.destroy();

    assert.equal(result?.id, "wh-1");
    assert.equal(requests.length, 1);
    assert.equal(requests[0].url, "https://webhook.example.test/hooks/breakpoint");
    assert.equal("Authorization" in requests[0].headers, false);
    assert.equal(requests[0].body.app, "oss-demo");
    assert.equal(requests[0].body.element.spec_id, "WID-010");
    assert.equal(requests[0].body.note, "Webhook feedback note");
  } finally {
    env.restore();
  }
});
