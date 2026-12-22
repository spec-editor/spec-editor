// @implements COM-3088
// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { init } from "../src/sdk.ts";
import {
  boostAccountUrl,
  boostConfigUrl,
  boostEstimateUrl,
  boostPayoutUrl,
  boostReallocateUrl,
  boostSubmitUrl,
  buildOwnerCheckoutUrl,
} from "../src/transport.ts";
import type {
  BoostConfig,
  BoostPaymentHandoff,
  FeedbackRequestItem,
} from "../src/types.ts";

interface MockBoostBackendState {
  config: BoostConfig;
  requests: FeedbackRequestItem[];
  boostSubmissions: Array<Record<string, unknown>>;
  estimateCalls: Array<{ requestId: string; amountUsd: number; mode: string | null }>;
  reallocations: Array<Record<string, unknown>>;
  payouts: Array<Record<string, unknown>>;
  accountLedger: {
    boosts: Array<Record<string, unknown>>;
    returns: Array<Record<string, unknown>>;
    reallocations: Array<Record<string, unknown>>;
    payout_requests: Array<Record<string, unknown>>;
  };
}

function createMockBoostBackend(
  config: BoostConfig,
  initialRequests: FeedbackRequestItem[],
): {
  state: MockBoostBackendState;
  fetchMock: ReturnType<typeof vi.fn>;
} {
  const state: MockBoostBackendState = {
    config,
    requests: initialRequests.map((r) => ({ ...r })),
    boostSubmissions: [],
    estimateCalls: [],
    reallocations: [],
    payouts: [],
    accountLedger: {
      boosts: [
        {
          boost_id: "bst-prev-1",
          request_id: "SRC-BP-900",
          amount_usd: 30,
          status: "refunded",
          refund_reason: "request_declined",
          created_at: "2026-12-01T10:00:00Z",
        },
      ],
      returns: [
        {
          return_id: "ret-prev-1",
          boost_id: "bst-prev-1",
          request_id: "SRC-BP-900",
          amount_usd: 30,
          reason: "request_declined",
          created_at: "2026-12-02T10:00:00Z",
        },
      ],
      reallocations: [],
      payout_requests: [],
    },
  };

  const computeAvailableBalance = (): number => {
    const returned = state.accountLedger.returns.reduce((acc, r) => acc + Number(r.amount_usd ?? 0), 0);
    const reallocated = state.accountLedger.reallocations.reduce(
      (acc, r) => acc + Number(r.amount_usd ?? 0),
      0,
    );
    const paidOut = state.accountLedger.payout_requests.reduce(
      (acc, p) => acc + Number(p.amount_usd ?? 0),
      0,
    );
    return Number(Math.max(0, returned - reallocated - paidOut).toFixed(2));
  };

  const fetchMock = vi.fn(async (input: string | URL | Request, initReq?: RequestInit) => {
    const url = String(input);
    const method = (initReq?.method ?? "GET").toUpperCase();
    const parsed = new URL(url);

    if (method === "GET" && parsed.pathname.endsWith("/hooks/breakpoint/requests")) {
      return new Response(
        JSON.stringify({ requests: state.requests, vote_enabled: true }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }

    const voteMatch = parsed.pathname.match(/\/hooks\/breakpoint\/requests\/([^/]+)\/vote$/);
    if (method === "POST" && voteMatch) {
      const requestId = decodeURIComponent(voteMatch[1]);
      const req = state.requests.find((r) => r.id === requestId);
      if (!req) {
        return new Response(JSON.stringify({ error: "not found" }), { status: 404 });
      }
      req.likes += 1;
      return new Response(
        JSON.stringify({ id: req.id, likes: req.likes, voted: true, already_voted: false }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }

    if (method === "GET" && parsed.pathname.endsWith("/hooks/breakpoint/boost/config")) {
      return new Response(JSON.stringify(state.config), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }

    if (method === "GET" && parsed.pathname.endsWith("/hooks/breakpoint/boost/estimate")) {
      const requestId = parsed.searchParams.get("request_id") ?? "";
      const amountUsd = Number(parsed.searchParams.get("amount_usd") ?? "0");
      const mode = parsed.searchParams.get("mode");
      state.estimateCalls.push({ requestId, amountUsd, mode });

      const resolvedMode = mode === "committed_date" ? "committed_date" : state.config.mode;
      const estimatedSeconds = Math.round(86400 / (1 + amountUsd / 10));
      const committedDate =
        resolvedMode === "committed_date" ? "2026-12-20T12:00:00Z" : null;

      return new Response(
        JSON.stringify({
          request_id: requestId,
          amount_usd: amountUsd,
          mode: resolvedMode,
          estimated_seconds: estimatedSeconds,
          payment_kind: resolvedMode === "committed_date" ? "payment" : "donation",
          committed_date: committedDate,
          confirmation_policy: state.config.date_confirmation ?? "calculated",
          confirmation_status:
            resolvedMode === "committed_date"
              ? state.config.date_confirmation === "owner_confirmed"
                ? "pending_owner_confirmation"
                : "calculated"
              : "not_applicable",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }

    if (method === "POST" && parsed.pathname.endsWith("/hooks/breakpoint/boost/submit")) {
      const body = JSON.parse(String(initReq?.body ?? "{}")) as Record<string, unknown>;
      state.boostSubmissions.push(body);
      const boostId = `bst-new-${state.boostSubmissions.length}`;
      const amountUsd = Number(body.amount_usd ?? 0);
      state.accountLedger.boosts.push({
        boost_id: boostId,
        request_id: body.request_id,
        amount_usd: amountUsd,
        status: "active",
        created_at: "2026-12-16T10:00:00Z",
      });
      return new Response(
        JSON.stringify({
          boost_id: boostId,
          request_id: body.request_id,
          amount_usd: amountUsd,
          currency: body.currency ?? "USD",
          mode: body.mode ?? state.config.mode,
          committed_date: body.committed_date ?? null,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }

    if (method === "GET" && parsed.pathname.endsWith("/hooks/breakpoint/boost/account")) {
      const userId = parsed.searchParams.get("user_id") ?? "";
      const totalBoosted = state.accountLedger.boosts.reduce(
        (acc, b) => acc + Number(b.amount_usd ?? 0),
        0,
      );
      const totalReturned = state.accountLedger.returns.reduce(
        (acc, r) => acc + Number(r.amount_usd ?? 0),
        0,
      );
      return new Response(
        JSON.stringify({
          user_id: userId,
          available_balance_usd: computeAvailableBalance(),
          total_boosted_usd: totalBoosted,
          total_returned_usd: totalReturned,
          boosts: state.accountLedger.boosts,
          returns: state.accountLedger.returns,
          reallocations: state.accountLedger.reallocations,
          payout_requests: state.accountLedger.payout_requests,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }

    if (method === "POST" && parsed.pathname.endsWith("/hooks/breakpoint/boost/reallocate")) {
      const body = JSON.parse(String(initReq?.body ?? "{}")) as Record<string, unknown>;
      state.reallocations.push(body);
      const amountUsd = Number(body.amount_usd ?? 0);
      state.accountLedger.reallocations.push({
        reallocation_id: `rea-${state.reallocations.length}`,
        target_request_id: body.target_request_id,
        amount_usd: amountUsd,
        created_at: "2026-12-16T11:00:00Z",
      });
      return new Response(
        JSON.stringify({
          reallocation_id: `rea-${state.reallocations.length}`,
          user_id: body.user_id,
          target_request_id: body.target_request_id,
          amount_usd: amountUsd,
          available_balance_usd: computeAvailableBalance(),
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }

    if (method === "POST" && parsed.pathname.endsWith("/hooks/breakpoint/boost/payout")) {
      const body = JSON.parse(String(initReq?.body ?? "{}")) as Record<string, unknown>;
      state.payouts.push(body);
      const amountUsd = Number(body.amount_usd ?? 0);
      const payoutId = `pay-${state.payouts.length}`;
      state.accountLedger.payout_requests.push({
        payout_id: payoutId,
        amount_usd: amountUsd,
        status: "requested",
        note: body.note ?? "",
        created_at: "2026-12-16T12:00:00Z",
      });
      return new Response(
        JSON.stringify({
          payout_id: payoutId,
          user_id: body.user_id,
          amount_usd: amountUsd,
          status: "requested",
          recipient: "product_owner",
          available_balance_usd: computeAvailableBalance(),
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }

    return new Response(JSON.stringify({ error: "not found" }), { status: 404 });
  });

  return { state, fetchMock };
}

async function flushMicrotasks(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 0));
}

function getShadow(): ShadowRoot {
  const host = document.getElementById("spec-editor-sdk-host");
  expect(host?.shadowRoot).toBeTruthy();
  return host!.shadowRoot!;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
  sessionStorage.clear();
  document.body.innerHTML = "";
  document.getElementById("spec-editor-sdk-host")?.remove();
});

describe("COM-3088 Boost transport URL builders", () => {
  it("derives all Boost endpoints from hooksUrl and builds owner checkout URL", () => {
    const endpoint = "https://feedback.acme.test/";
    expect(boostConfigUrl(endpoint)).toBe("https://feedback.acme.test/hooks/breakpoint/boost/config");
    expect(boostEstimateUrl(endpoint, "SRC-BP-101", 25, "estimate")).toBe(
      "https://feedback.acme.test/hooks/breakpoint/boost/estimate?request_id=SRC-BP-101&amount_usd=25&mode=estimate",
    );
    expect(boostSubmitUrl(endpoint)).toBe("https://feedback.acme.test/hooks/breakpoint/boost/submit");
    expect(boostAccountUrl(endpoint, "user-alice")).toBe(
      "https://feedback.acme.test/hooks/breakpoint/boost/account?user_id=user-alice",
    );
    expect(boostReallocateUrl(endpoint)).toBe(
      "https://feedback.acme.test/hooks/breakpoint/boost/reallocate",
    );
    expect(boostPayoutUrl(endpoint)).toBe("https://feedback.acme.test/hooks/breakpoint/boost/payout");

    const checkout = buildOwnerCheckoutUrl(
      {
        provider: "customer-stripe",
        checkout_url: "https://pay.customer.example/checkout",
        account_id: "acct_owner_123",
      },
      { requestId: "SRC-BP-101", userId: "user-alice", amount: 50, currency: "USD" },
    );
    expect(checkout).toBe(
      "https://pay.customer.example/checkout?request_id=SRC-BP-101&amount=50&currency=USD&user_id=user-alice",
    );
  });
});

describe("COM-3088 boost_request and owner payment handoff", () => {
  it("fetches config and shortening delivery estimates, hands off payment to owner channel, and records the boost", async () => {
    const ownerChannel = {
      provider: "owner-stripe",
      label: "Acme Payments",
      checkout_url: "https://pay.acme.example/boost",
      account_id: "acct_acme_99",
    };
    const { state, fetchMock } = createMockBoostBackend(
      {
        enabled: true,
        mode: "estimate",
        payment_channel: ownerChannel,
        currency: "USD",
        min_amount: 5,
        max_amount: 100,
      },
      [{ id: "SRC-BP-101", title: "Export invoice as PDF", state: "asked", likes: 4, app: "acme-shop" }],
    );
    vi.stubGlobal("fetch", fetchMock);

    const handoffs: BoostPaymentHandoff[] = [];
    const sdk = init({
      endpoint: "https://feedback.acme.test",
      token: "tok-owner",
      app: "acme-shop",
      userId: "user-alice",
      onBoostPayment: async (handoff) => {
        handoffs.push(handoff);
        return { payment_reference: "owner_rcpt_777" };
      },
    });

    try {
      const cfg = await sdk.getBoostConfig();
      expect(cfg.enabled).toBe(true);
      expect(cfg.payment_channel?.provider).toBe("owner-stripe");

      const estSmall = await sdk.estimateBoost("SRC-BP-101", 10);
      const estLarge = await sdk.estimateBoost("SRC-BP-101", 50);
      expect(estLarge.estimated_seconds).toBeLessThan(estSmall.estimated_seconds);
      expect(estLarge.payment_kind).toBe("donation");

      const submitted = await sdk.boostRequest("SRC-BP-101", 50, estLarge);
      expect(submitted).not.toBeNull();
      expect(submitted!.amount).toBe(50);
      expect(submitted!.request_id).toBe("SRC-BP-101");

      // Owner's payment channel handled the full payment; spec-editor took no share.
      expect(handoffs).toHaveLength(1);
      expect(handoffs[0]).toMatchObject({
        request_id: "SRC-BP-101",
        user_id: "user-alice",
        amount: 50,
        currency: "USD",
        mode: "estimate",
        channel: ownerChannel,
      });
      expect(handoffs[0].checkout_url).toContain("https://pay.acme.example/boost");

      expect(state.boostSubmissions).toHaveLength(1);
      expect(state.boostSubmissions[0]).toMatchObject({
        request_id: "SRC-BP-101",
        user_id: "user-alice",
        amount_usd: 50,
        payment_reference: "owner_rcpt_777",
        payment_channel: {
          provider: "owner-stripe",
          account_id: "acct_acme_99",
          label: "Acme Payments",
        },
      });
    } finally {
      sdk.destroy();
    }
  });

  it("opens owner checkout_url via window.open when no onBoostPayment hook is set, and aborts if cancelled", async () => {
    const { state, fetchMock } = createMockBoostBackend(
      {
        enabled: true,
        mode: "committed_date",
        date_confirmation: "calculated",
        payment_channel: {
          provider: "owner-checkout",
          checkout_url: "https://billing.customer.test/pay",
        },
      },
      [{ id: "SRC-BP-201", title: "SSO login", state: "asked", likes: 2, app: "acme-shop" }],
    );
    vi.stubGlobal("fetch", fetchMock);
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);

    const sdk = init({
      endpoint: "https://feedback.acme.test",
      token: "tok-owner",
      app: "acme-shop",
      userId: "user-bob",
    });

    try {
      const res = await sdk.boostRequest("SRC-BP-201", 40);
      expect(res).not.toBeNull();
      expect(res!.mode).toBe("committed_date");
      expect(res!.committed_date).toBe("2026-12-20T12:00:00Z");
      expect(openSpy).toHaveBeenCalledTimes(1);
      expect(openSpy.mock.calls[0][0]).toContain("https://billing.customer.test/pay");
      expect(openSpy.mock.calls[0][0]).toContain("amount=40");
      expect(state.boostSubmissions).toHaveLength(1);
    } finally {
      sdk.destroy();
    }

    // Cancelled payment in owner channel must not record any boost.
    const sdkCancelled = init({
      endpoint: "https://feedback.acme.test",
      token: "tok-owner",
      app: "acme-shop",
      userId: "user-bob",
      onBoostPayment: async () => ({ paid: false }),
    });
    try {
      const cancelled = await sdkCancelled.boostRequest("SRC-BP-201", 40);
      expect(cancelled).toBeNull();
      expect(state.boostSubmissions).toHaveLength(1);
    } finally {
      sdkCancelled.destroy();
    }
  });

  it("refuses boostRequest when Boost is off or no owner payment channel is configured", async () => {
    const { fetchMock } = createMockBoostBackend(
      {
        enabled: true,
        mode: "estimate",
        payment_channel: null,
      },
      [{ id: "SRC-BP-301", title: "Dark theme", state: "asked", likes: 1, app: "acme-shop" }],
    );
    vi.stubGlobal("fetch", fetchMock);

    const sdk = init({
      endpoint: "https://feedback.acme.test",
      token: "tok-owner",
      app: "acme-shop",
      userId: "user-alice",
    });

    try {
      await expect(sdk.boostRequest("SRC-BP-301", 20)).rejects.toThrow(/payment channel|disabled/i);
    } finally {
      sdk.destroy();
    }
  });
});

describe("COM-3088 fetch_boost_account, reallocation, payout and panel wiring", () => {
  it("loads user internal account history, reallocates returned balance, and requests owner payout", async () => {
    const { state, fetchMock } = createMockBoostBackend(
      {
        enabled: true,
        mode: "estimate",
        payment_channel: { provider: "owner-stripe", label: "Acme Pay" },
      },
      [
        { id: "SRC-BP-101", title: "Export invoice as PDF", state: "asked", likes: 5, app: "acme-shop" },
        { id: "SRC-BP-102", title: "Dark mode", state: "asked", likes: 3, app: "acme-shop" },
      ],
    );
    vi.stubGlobal("fetch", fetchMock);

    const sdk = init({
      endpoint: "https://feedback.acme.test",
      token: "tok-owner",
      app: "acme-shop",
      userId: "user-alice",
    });

    try {
      const account = await sdk.fetchBoostAccount();
      expect(account.user_id).toBe("user-alice");
      expect(account.available_balance).toBe(30);
      expect(account.total_boosted).toBe(30);
      expect(account.total_returned).toBe(30);
      expect(account.entries.map((e) => e.kind)).toEqual(["boost", "refund"]);

      const reallocated = await sdk.reallocateBoostBalance("SRC-BP-102", 12);
      expect(reallocated.target_request_id).toBe("SRC-BP-102");
      expect(reallocated.amount).toBe(12);
      expect(reallocated.available_balance).toBe(18);
      expect(state.reallocations).toHaveLength(1);

      const payout = await sdk.requestBoostPayout(18, "Please refund to original card");
      expect(payout.payout_id).toBe("pay-1");
      expect(payout.amount).toBe(18);
      expect(payout.status).toBe("requested");
      expect(payout.available_balance).toBe(0);
      expect(state.payouts).toHaveLength(1);

      const refreshed = await sdk.fetchBoostAccount();
      expect(refreshed.available_balance).toBe(0);
      expect(refreshed.entries.map((e) => e.kind)).toEqual([
        "boost",
        "refund",
        "reallocation",
        "payout_request",
      ]);
    } finally {
      sdk.destroy();
    }
  });

  it("wires openFeedbackPanel -> vote -> Boost dialog -> estimate, submit, and account loading", async () => {
    const { state, fetchMock } = createMockBoostBackend(
      {
        enabled: true,
        mode: "estimate",
        payment_channel: {
          provider: "owner-stripe",
          label: "Acme Stripe",
          checkout_url: "https://pay.acme.test/checkout",
        },
        min_amount: 5,
        max_amount: 100,
        step_amount: 5,
        default_amount: 15,
      },
      [
        { id: "SRC-BP-101", title: "Export invoice as PDF", state: "asked", likes: 5, app: "acme-shop" },
        { id: "SRC-BP-102", title: "Dark mode", state: "asked", likes: 3, app: "acme-shop" },
      ],
    );
    vi.stubGlobal("fetch", fetchMock);

    const onBoostPayment = vi.fn(async () => ({ payment_reference: "rcpt-panel-1" }));
    const sdk = init({
      endpoint: "https://feedback.acme.test",
      token: "tok-owner",
      app: "acme-shop",
      userId: "user-alice",
      onBoostPayment,
    });

    try {
      await sdk.openFeedbackPanel();
      const shadow = getShadow();

      // Vote on first request to reveal Boost button
      const voteBtn = shadow.querySelector<HTMLButtonElement>(
        '[data-request-id="SRC-BP-101"] .vote-btn',
      );
      expect(voteBtn).toBeTruthy();
      voteBtn!.click();
      await flushMicrotasks();

      const boostBtn = shadow.querySelector<HTMLButtonElement>(
        '[data-request-id="SRC-BP-101"] [data-boost-id="SRC-BP-101"]',
      );
      expect(boostBtn).toBeTruthy();
      boostBtn!.click();
      await flushMicrotasks();

      // Boost dialog opened, fetched initial estimate & internal account
      const slider = shadow.querySelector<HTMLInputElement>('[data-boost-slider="amount"]');
      expect(slider).toBeTruthy();
      const accountBalance = shadow.querySelector<HTMLElement>("[data-account-balance]");
      expect(accountBalance?.getAttribute("data-account-balance")).toBe("30");

      // Increase slider amount and submit boost
      slider!.value = "45";
      slider!.dispatchEvent(new Event("input"));
      await flushMicrotasks();

      const submitBtn = shadow.querySelector<HTMLButtonElement>('[data-action="submit-boost"]');
      expect(submitBtn).toBeTruthy();
      submitBtn!.click();
      await flushMicrotasks();

      expect(onBoostPayment).toHaveBeenCalledTimes(1);
      expect(state.boostSubmissions).toHaveLength(1);
      expect(state.boostSubmissions[0]).toMatchObject({
        request_id: "SRC-BP-101",
        amount_usd: 45,
        payment_reference: "rcpt-panel-1",
      });
    } finally {
      sdk.destroy();
    }
  });
});
