// @implements COM-2998
import { test } from "node:test";
import assert from "node:assert/strict";
import { JSDOM } from "jsdom";
import { DISCLOSURE_STORAGE_KEY, SpecEditorSdkImpl } from "../src/sdk.ts";
import { SdkUi } from "../src/ui.ts";

interface FetchCall {
  url: string;
  init?: RequestInit;
}

function createTestEnv(url = "https://shop.acme.test/checkout?tab=shipping") {
  const dom = new JSDOM(
    `<!doctype html>
    <html>
      <head><title>Checkout — Acme Shop</title></head>
      <body>
        <main data-spec-id="SCR-010">
          <button id="pay-btn" data-spec-id="WID-042">Pay now</button>
        </main>
      </body>
    </html>`,
    { url },
  );

  const calls: FetchCall[] = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    return new Response(
      JSON.stringify({
        id: "SRC-BP-001",
        deep_links: { web: "http://127.0.0.1:4300/inbox/SRC-BP-001" },
      }),
      { status: 201, headers: { "Content-Type": "application/json" } },
    );
  }) as typeof fetch;

  const doc = dom.window.document;
  const win = dom.window as unknown as Window;
  const button = doc.getElementById("pay-btn")!;

  const cleanup = () => {
    globalThis.fetch = origFetch;
    dom.window.close();
  };

  return { dom, doc, win, button, calls, cleanup };
}

function getShadow(doc: Document): ShadowRoot {
  const host = doc.getElementById("spec-editor-sdk-host");
  assert.ok(host && host.shadowRoot, "SDK shadow host should be mounted");
  return host.shadowRoot;
}

async function flushMicrotasks(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 0));
}

test("first interactive remark shows destination and sent fields, blocks until confirmed, and cancels cleanly", async () => {
  const { doc, win, button, calls, cleanup } = createTestEnv();
  const sdk = new SpecEditorSdkImpl(
    {
      endpoint: "https://feedback.acme.test",
      token: "tok-123",
      app: "acme-shop",
      successToastMs: 0,
    },
    doc,
    win,
  );

  try {
    const shadow = getShadow(doc);

    // First attempt: capture opens composeNote with the first-remark disclosure.
    const firstAttempt = sdk.capture(button);
    await flushMicrotasks();

    // Nothing sent before confirmation.
    assert.equal(calls.length, 0, "must not POST before user confirms");

    const disclosureEl = shadow.querySelector('[data-disclosure="first-remark"]');
    assert.ok(disclosureEl, "disclosure panel must be shown before first remark");
    const text = disclosureEl.textContent ?? "";
    assert.match(text, /https:\/\/feedback\.acme\.test\/hooks\/breakpoint/, "shows destination endpoint");
    assert.match(text, /acme-shop/, "shows product name");
    assert.match(text, /\/checkout\?tab=shipping/, "shows page route");
    assert.match(text, /Checkout — Acme Shop/, "shows page title");
    assert.match(text, /WID-042/, "shows pointed element");
    assert.match(text, /Remark text/i, "mentions remark text");

    // Cancel must send nothing and keep disclosure unacknowledged.
    const cancelBtn = Array.from(shadow.querySelectorAll("button")).find((b) => b.textContent === "Cancel");
    assert.ok(cancelBtn, "Cancel button present");
    cancelBtn.click();
    await firstAttempt;

    assert.equal(calls.length, 0, "cancelling must not send any remark");
    assert.equal(win.localStorage.getItem(DISCLOSURE_STORAGE_KEY), null, "cancel must not acknowledge disclosure");

    // Second attempt still shows disclosure because the user did not confirm yet.
    const secondAttempt = sdk.capture(button);
    await flushMicrotasks();

    assert.ok(shadow.querySelector('[data-disclosure="first-remark"]'), "disclosure still shown after prior cancel");
    assert.equal(calls.length, 0, "still nothing sent before confirmation");

    const input = shadow.querySelector<HTMLInputElement>('input[aria-label="Breakpoint note"]');
    assert.ok(input, "note input present");
    input.value = "Button does not respond";

    const submitBtn = Array.from(shadow.querySelectorAll("button")).find((b) => b.textContent === "Submit");
    assert.ok(submitBtn, "Submit button present");
    submitBtn.click();
    const result = await secondAttempt;

    assert.equal(calls.length, 1, "POST fires once user confirms");
    assert.equal(calls[0].url, "https://feedback.acme.test/hooks/breakpoint");
    assert.equal(result?.id, "SRC-BP-001");
    const body = JSON.parse(String(calls[0].init?.body));
    assert.equal(body.app, "acme-shop");
    assert.equal(body.note, "Button does not respond");

    // Subsequent remark in the same session does NOT re-show the first-remark disclosure.
    const thirdAttempt = sdk.capture(button);
    await flushMicrotasks();
    assert.equal(
      shadow.querySelector('[data-disclosure="first-remark"]'),
      null,
      "disclosure is not shown again after acknowledgement",
    );
    const submitBtn2 = Array.from(shadow.querySelectorAll("button")).find((b) => b.textContent === "Submit");
    assert.ok(submitBtn2);
    submitBtn2.click();
    await thirdAttempt;
    assert.equal(calls.length, 2);
  } finally {
    sdk.destroy();
    cleanup();
  }
});

test("explicit-note capture blocks on first-remark disclosure showing exact remark text until confirmed", async () => {
  const { doc, win, button, calls, cleanup } = createTestEnv();
  const sdk = new SpecEditorSdkImpl(
    {
      endpoint: "https://feedback.acme.test",
      token: "tok-123",
      app: "acme-shop",
      successToastMs: 0,
    },
    doc,
    win,
  );

  try {
    const shadow = getShadow(doc);

    const first = sdk.capture(button, "Total ignores promo code");
    await flushMicrotasks();

    assert.equal(calls.length, 0, "must not POST before disclosure confirmation");
    const disclosureEl = shadow.querySelector('[data-disclosure="first-remark"]');
    assert.ok(disclosureEl, "disclosure must be rendered for explicit-note capture");
    const text = disclosureEl.textContent ?? "";
    assert.match(text, /https:\/\/feedback\.acme\.test\/hooks\/breakpoint/);
    assert.match(text, /acme-shop/);
    assert.match(text, /\/checkout\?tab=shipping/);
    assert.match(text, /Checkout — Acme Shop/);
    assert.match(text, /WID-042/);
    assert.match(text, /Total ignores promo code/);

    // Cancel sends nothing.
    const cancelBtn = Array.from(shadow.querySelectorAll("button")).find((b) => b.textContent === "Cancel");
    assert.ok(cancelBtn);
    cancelBtn.click();
    await first;
    assert.equal(calls.length, 0);

    // Retry and confirm sends the remark.
    const second = sdk.capture(button, "Total ignores promo code");
    await flushMicrotasks();
    const confirmBtn = Array.from(shadow.querySelectorAll("button")).find((b) => b.textContent === "Confirm & Send");
    assert.ok(confirmBtn, "Confirm & Send button present");
    confirmBtn.click();
    await second;
    assert.equal(calls.length, 1);

    // Next explicit-note capture skips disclosure because it was already confirmed for this endpoint.
    await sdk.capture(button, "Follow-up remark");
    assert.equal(calls.length, 2);
  } finally {
    sdk.destroy();
    cleanup();
  }
});

test("SdkUi.showFirstRemarkDisclosure cancels on Escape and re-discloses when endpoint changes", async () => {
  const { doc, win, button, calls, cleanup } = createTestEnv();

  try {
    // Direct SdkUi test: Escape cancels without confirming.
    const ui = new SdkUi(doc, { showButton: false, onButtonToggle: () => {} });
    const pending = ui.showFirstRemarkDisclosure({
      endpoint: "https://one.acme.test/hooks/breakpoint",
      product: "acme-shop",
      route: "/checkout",
      title: "Checkout",
      element: "WID-042",
      remark: "Test remark",
    });
    doc.dispatchEvent(new win.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    const confirmed = await pending;
    assert.equal(confirmed, false, "Escape must reject disclosure confirmation");
    ui.destroy();

    // Pre-acknowledge endpoint A, then init with endpoint B -> must disclose again.
    win.localStorage.setItem(DISCLOSURE_STORAGE_KEY, "https://old.acme.test/hooks/breakpoint");
    const sdk = new SpecEditorSdkImpl(
      {
        endpoint: "https://new.acme.test",
        token: "tok-123",
        app: "acme-shop",
        note: false,
        successToastMs: 0,
      },
      doc,
      win,
    );
    try {
      const shadow = getShadow(doc);
      const capturePromise = sdk.capture(button);
      await flushMicrotasks();

      assert.equal(calls.length, 0, "new endpoint requires confirmation before sending");
      const disclosureEl = shadow.querySelector('[data-disclosure="first-remark"]');
      assert.ok(disclosureEl, "disclosure shown for new endpoint");
      assert.match(disclosureEl.textContent ?? "", /https:\/\/new\.acme\.test\/hooks\/breakpoint/);

      const confirmBtn = Array.from(shadow.querySelectorAll("button")).find((b) => b.textContent === "Confirm & Send");
      assert.ok(confirmBtn);
      confirmBtn.click();
      await capturePromise;
      assert.equal(calls.length, 1);
      assert.equal(calls[0].url, "https://new.acme.test/hooks/breakpoint");
    } finally {
      sdk.destroy();
    }
  } finally {
    cleanup();
  }
});
