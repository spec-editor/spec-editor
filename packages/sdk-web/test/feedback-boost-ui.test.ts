// @implements COM-3087
// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { SdkUi, isBoostAvailable } from "../src/ui.ts";
import type {
  BoostAccountSummary,
  BoostConfig,
  BoostDeliveryEstimate,
  FeedbackRequestItem,
  SpecEditorSdkConfig,
} from "../src/types.ts";

async function flushMicrotasks(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 0));
}

function getShadow(): ShadowRoot {
  const host = document.getElementById("spec-editor-sdk-host");
  expect(host?.shadowRoot).toBeTruthy();
  return host!.shadowRoot!;
}

const SAMPLE_REQUESTS: FeedbackRequestItem[] = [
  { id: "SRC-BP-101", title: "Export orders as CSV", state: "asked", likes: 4 },
  { id: "SRC-BP-102", title: "Bulk tag editor", state: "in work", likes: 7 },
];

afterEach(() => {
  document.body.innerHTML = "";
  document.getElementById("spec-editor-sdk-host")?.remove();
});

describe("COM-3087 open_boost_dialog", () => {
  it("keeps Boost controls hidden when Boost is off by default or no owner payment channel is set (E3, E6)", async () => {
    // SpecEditorSdkConfig allows optional boostEnabled / boostConfig, both off by default.
    const defaultSdkConfig: SpecEditorSdkConfig = {
      endpoint: "https://feedback.acme.test",
      token: "tok-owner",
      app: "acme-shop",
    };
    expect(defaultSdkConfig.boostEnabled).toBeUndefined();
    expect(isBoostAvailable(defaultSdkConfig.boostConfig, defaultSdkConfig.boostEnabled)).toBe(false);

    // Enabled without a payment channel must stay hidden.
    const noChannelConfig: BoostConfig = {
      enabled: true,
      mode: "estimate",
      payment_channel: null,
    };
    expect(isBoostAvailable(noChannelConfig)).toBe(false);

    const ui = new SdkUi(document, { showButton: true, onButtonToggle: () => {} });
    try {
      const onBoost = vi.fn();
      ui.showFeedbackPanel({
        requests: SAMPLE_REQUESTS,
        requestListEnabled: true,
        voteEnabled: true,
        boostConfig: noChannelConfig,
        onVote: async (req) => ({ id: req.id, likes: req.likes + 1, voted: true, already_voted: false }),
        onBoost,
        onAddOwn: () => {},
      });

      const shadow = getShadow();
      const voteBtn = shadow.querySelector<HTMLButtonElement>('[data-vote-id="SRC-BP-101"]')!;
      voteBtn.click();
      await flushMicrotasks();

      expect(voteBtn.textContent).toBe("Voted");
      expect(shadow.querySelectorAll("[data-boost-id]")).toHaveLength(0);

      // Direct call to openBoostDialog with disabled/no-channel config keeps dialog hidden.
      ui.openBoostDialog({
        request: SAMPLE_REQUESTS[0],
        config: noChannelConfig,
        onEstimate: (req, amount) => ({
          request_id: req.id,
          amount,
          mode: "estimate",
          estimated_seconds: 86400,
        }),
      });
      expect(shadow.querySelector('[data-dialog="boost"]')).toBeNull();
    } finally {
      ui.destroy();
    }
  });

  it("shows Boost button after voting and opens Estimate-mode slider dialog where higher amounts shorten delivery time (E1, E2, E3)", async () => {
    const ui = new SdkUi(document, { showButton: true, onButtonToggle: () => {} });
    const estimateConfig: BoostConfig = {
      enabled: true,
      mode: "estimate",
      payment_channel: {
        provider: "customer-stripe",
        label: "Acme Stripe",
      },
      currency: "USD",
      min_amount: 10,
      max_amount: 100,
      step_amount: 10,
      default_amount: 10,
    };

    const submitSpy = vi.fn(async (req: FeedbackRequestItem, amount: number) => ({
      boost_id: "bst-1",
      request_id: req.id,
      amount,
      currency: "USD",
      mode: "estimate" as const,
    }));

    const estimateFn = (req: FeedbackRequestItem, amount: number): BoostDeliveryEstimate => ({
      request_id: req.id,
      amount,
      mode: "estimate",
      // Higher amount shortens delivery time monotonically.
      estimated_seconds: Math.max(3600, Math.round(172800 / (amount / 10))),
      payment_kind: "donation",
    });

    try {
      ui.showFeedbackPanel({
        requests: SAMPLE_REQUESTS,
        requestListEnabled: true,
        voteEnabled: true,
        boostConfig: estimateConfig,
        onVote: async (req) => ({ id: req.id, likes: req.likes + 1, voted: true, already_voted: false }),
        onBoost: (req) => {
          ui.openBoostDialog({
            request: req,
            config: estimateConfig,
            availableRequests: SAMPLE_REQUESTS,
            onEstimate: estimateFn,
            onSubmitBoost: submitSpy,
          });
        },
        onAddOwn: () => {},
      });

      const shadow = getShadow();
      // Before voting, no Boost button is shown on SRC-BP-101.
      expect(shadow.querySelector('[data-boost-id="SRC-BP-101"]')).toBeNull();

      // Vote on SRC-BP-101 -> Boost button appears.
      shadow.querySelector<HTMLButtonElement>('[data-vote-id="SRC-BP-101"]')!.click();
      await flushMicrotasks();

      const boostBtn = shadow.querySelector<HTMLButtonElement>('[data-boost-id="SRC-BP-101"]');
      expect(boostBtn).toBeTruthy();
      expect(boostBtn!.textContent).toBe("Boost");

      // Click Boost -> opens slider dialog in Estimate mode.
      boostBtn!.click();
      await flushMicrotasks();

      const dialog = shadow.querySelector<HTMLElement>('[data-dialog="boost"]');
      expect(dialog).toBeTruthy();
      expect(dialog!.getAttribute("data-boost-mode")).toBe("estimate");
      expect(dialog!.querySelector('[data-boost-channel="customer-stripe"]')?.textContent).toContain("Acme Stripe");

      // Estimate mode labels time as approximate and boost as a donation.
      const modeLabel = dialog!.querySelector('[data-boost-mode-label="estimate"]')!.textContent!.toLowerCase();
      expect(modeLabel).toContain("donation");
      expect(modeLabel).toContain("approximate");

      const slider = dialog!.querySelector<HTMLInputElement>('[data-boost-slider="amount"]')!;
      const deliveryEl = dialog!.querySelector<HTMLElement>('[data-boost-delivery="true"]')!;
      const initialSeconds = Number(deliveryEl.getAttribute("data-estimated-seconds"));
      expect(deliveryEl.getAttribute("data-boost-estimate-kind")).toBe("approximate");
      expect(deliveryEl.textContent!.toLowerCase()).toContain("approximate");
      expect(deliveryEl.textContent!.toLowerCase()).toContain("donation");

      // Increasing the slider amount shortens the displayed delivery time.
      slider.value = "80";
      slider.dispatchEvent(new Event("input", { bubbles: true }));
      await flushMicrotasks();

      const fasterSeconds = Number(deliveryEl.getAttribute("data-estimated-seconds"));
      expect(fasterSeconds).toBeLessThan(initialSeconds);
      expect(dialog!.querySelector('[data-boost-amount="true"]')?.textContent).toBe("$80");

      const submitBtn = dialog!.querySelector<HTMLButtonElement>('[data-action="submit-boost"]')!;
      expect(submitBtn.textContent).toContain("Donate $80");
      submitBtn.click();
      await flushMicrotasks();

      expect(submitSpy).toHaveBeenCalledTimes(1);
      expect(submitSpy.mock.calls[0][0].id).toBe("SRC-BP-101");
      expect(submitSpy.mock.calls[0][1]).toBe(80);
    } finally {
      ui.destroy();
    }
  });

  it("shows Committed date mode as payment for delivery by calculated or owner-confirmed date (E2)", async () => {
    const ui = new SdkUi(document, { showButton: true, onButtonToggle: () => {} });
    const committedConfig: BoostConfig = {
      enabled: true,
      mode: "committed_date",
      date_confirmation: "owner_confirmed",
      payment_channel: {
        provider: "customer-invoice",
        label: "Acme Billing",
      },
      min_amount: 25,
      max_amount: 200,
      step_amount: 25,
      default_amount: 50,
    };

    try {
      // Pending owner confirmation when date_confirmed is false.
      ui.openBoostDialog({
        request: SAMPLE_REQUESTS[0],
        config: committedConfig,
        onEstimate: async (req, amount) => ({
          request_id: req.id,
          amount,
          mode: "committed_date",
          estimated_seconds: amount >= 100 ? 43200 : 129600,
          committed_date: amount >= 100 ? "2026-12-18" : "2026-12-20",
          requires_owner_confirmation: true,
          date_confirmed: amount >= 100,
          payment_kind: "payment",
        }),
      });
      await flushMicrotasks();

      const shadow = getShadow();
      const dialog = shadow.querySelector<HTMLElement>('[data-dialog="boost"]')!;
      const modeLabel = dialog.querySelector('[data-boost-mode-label="committed_date"]')!.textContent!.toLowerCase();
      expect(modeLabel).toContain("payment");
      expect(modeLabel).toContain("committed date");

      const deliveryEl = dialog.querySelector<HTMLElement>('[data-boost-delivery="true"]')!;
      expect(deliveryEl.getAttribute("data-boost-date-status")).toBe("pending_owner_confirmation");
      expect(deliveryEl.textContent!.toLowerCase()).toContain("pending owner confirmation");
      expect(deliveryEl.textContent!.toLowerCase()).toContain("payment for delivery");

      // Move slider to 100 where owner-confirmed date is returned.
      const slider = dialog.querySelector<HTMLInputElement>('[data-boost-slider="amount"]')!;
      slider.value = "100";
      slider.dispatchEvent(new Event("input", { bubbles: true }));
      await flushMicrotasks();

      expect(deliveryEl.getAttribute("data-boost-date-status")).toBe("confirmed");
      expect(deliveryEl.textContent).toContain("2026-12-18");
      expect(deliveryEl.textContent!.toLowerCase()).toContain("payment for delivery");
      expect(dialog.querySelector('[data-action="submit-boost"]')?.textContent).toContain("Pay $100 for delivery");
    } finally {
      ui.destroy();
    }
  });

  it("displays internal account history and lets user reallocate returned balance or request owner payout (E4, E5)", async () => {
    const ui = new SdkUi(document, { showButton: true, onButtonToggle: () => {} });
    const config: BoostConfig = {
      enabled: true,
      mode: "estimate",
      payment_channel: { provider: "customer-stripe", label: "Acme Stripe" },
    };

    const initialAccount: BoostAccountSummary = {
      user_id: "user-alice",
      currency: "USD",
      available_balance: 30,
      total_boosted: 50,
      total_returned: 30,
      entries: [
        {
          id: "ent-1",
          kind: "boost",
          amount: 50,
          request_id: "SRC-BP-099",
          request_title: "Legacy export",
          created_at: "2026-12-10T10:00:00Z",
        },
        {
          id: "ent-2",
          kind: "refund",
          amount: 30,
          request_id: "SRC-BP-099",
          request_title: "Legacy export",
          reason: "request declined",
          created_at: "2026-12-12T10:00:00Z",
        },
      ],
    };

    const reallocateCalls: Array<{ targetRequestId: string; amount: number }> = [];
    const payoutCalls: number[] = [];

    try {
      // 1. Test reallocating returned balance to another request.
      ui.openBoostDialog({
        request: SAMPLE_REQUESTS[0],
        config,
        availableRequests: SAMPLE_REQUESTS,
        account: initialAccount,
        onEstimate: (req, amount) => ({
          request_id: req.id,
          amount,
          mode: "estimate",
          estimated_seconds: 86400,
        }),
        onReallocate: async (targetRequestId, amount) => {
          reallocateCalls.push({ targetRequestId, amount });
          return {
            target_request_id: targetRequestId,
            amount,
            available_balance: 0,
            account: {
              ...initialAccount,
              available_balance: 0,
              entries: [
                ...initialAccount.entries,
                {
                  id: "ent-3",
                  kind: "reallocation",
                  amount,
                  request_id: targetRequestId,
                  request_title: "Bulk tag editor",
                  created_at: "2026-12-16T12:00:00Z",
                },
              ],
            },
          };
        },
        onRequestPayout: async (amount) => {
          payoutCalls.push(amount);
          return {
            payout_id: "pay-1",
            amount,
            status: "requested",
            available_balance: 0,
          };
        },
      });
      await flushMicrotasks();

      const shadow = getShadow();
      const accountEl = shadow.querySelector<HTMLElement>('[data-boost-account="true"]')!;
      expect(accountEl.querySelector('[data-account-balance="30"]')?.textContent).toContain("$30");
      expect(accountEl.querySelector('[data-account-entry-id="ent-1"]')?.textContent).toContain("Boost");
      expect(accountEl.querySelector('[data-account-entry-id="ent-2"]')?.textContent).toContain("Returned");
      expect(accountEl.querySelector('[data-account-entry-id="ent-2"]')?.textContent).toContain("request declined");

      const targetSelect = accountEl.querySelector<HTMLSelectElement>('[data-reallocate-target="true"]')!;
      expect(targetSelect.value).toBe("SRC-BP-102");
      accountEl.querySelector<HTMLButtonElement>('[data-action="reallocate-balance"]')!.click();
      await flushMicrotasks();

      expect(reallocateCalls).toEqual([{ targetRequestId: "SRC-BP-102", amount: 30 }]);
      expect(accountEl.querySelector('[data-account-balance="0"]')?.textContent).toContain("$0");
      expect(accountEl.querySelector('[data-account-entry-id="ent-3"]')?.textContent).toContain("Reallocated");

      // 2. Re-open with available balance to test requesting owner payout.
      ui.openBoostDialog({
        request: SAMPLE_REQUESTS[0],
        config,
        availableRequests: SAMPLE_REQUESTS,
        account: initialAccount,
        onEstimate: (req, amount) => ({
          request_id: req.id,
          amount,
          mode: "estimate",
          estimated_seconds: 86400,
        }),
        onRequestPayout: async (amount) => {
          payoutCalls.push(amount);
          return {
            payout_id: "pay-2",
            amount,
            status: "requested",
            available_balance: 0,
            account: {
              ...initialAccount,
              available_balance: 0,
              entries: [
                ...initialAccount.entries,
                {
                  id: "ent-4",
                  kind: "payout_request",
                  amount,
                  status: "requested",
                  created_at: "2026-12-16T12:05:00Z",
                },
              ],
            },
          };
        },
      });
      await flushMicrotasks();

      const payoutBtn = shadow.querySelector<HTMLButtonElement>('[data-action="request-payout"]')!;
      payoutBtn.click();
      await flushMicrotasks();

      expect(payoutCalls).toEqual([30]);
      expect(shadow.querySelector('[data-account-balance="0"]')?.textContent).toContain("$0");
      expect(shadow.querySelector('[data-account-entry-id="ent-4"]')?.textContent).toContain("Payout requested");
    } finally {
      ui.destroy();
    }
  });
});
