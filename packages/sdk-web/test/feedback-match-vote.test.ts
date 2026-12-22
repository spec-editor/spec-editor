// @implements COM-3004
// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { init } from "../src/sdk.ts";
import type { FeedbackRequestItem } from "../src/types.ts";

interface MockBackendState {
  requests: FeedbackRequestItem[];
  votersByRequest: Map<string, Set<string>>;
  createdSources: unknown[];
  voteCalls: Array<{ requestId: string; userId: string }>;
}

function createMockBackend(initial: FeedbackRequestItem[]): {
  state: MockBackendState;
  fetchMock: ReturnType<typeof vi.fn>;
} {
  const state: MockBackendState = {
    requests: initial.map((item) => ({ ...item })),
    votersByRequest: new Map(initial.map((item) => [item.id, new Set<string>()])),
    createdSources: [],
    voteCalls: [],
  };

  const fetchMock = vi.fn(async (input: string | URL | Request, initReq?: RequestInit) => {
    const url = String(input);
    const method = (initReq?.method ?? "GET").toUpperCase();

    if (method === "GET" && url.includes("/hooks/breakpoint/requests")) {
      const parsed = new URL(url);
      const appFilter = parsed.searchParams.get("app");
      const items = state.requests
        .filter((req) => !appFilter || !req.app || req.app === appFilter)
        .sort((a, b) => b.likes - a.likes || a.id.localeCompare(b.id));
      return new Response(JSON.stringify({ requests: items, vote_enabled: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }

    const voteMatch = url.match(/\/hooks\/breakpoint\/requests\/([^/]+)\/vote$/);
    if (method === "POST" && voteMatch) {
      const requestId = decodeURIComponent(voteMatch[1]);
      const body = JSON.parse(String(initReq?.body ?? "{}")) as { user_id?: string };
      const userId = String(body.user_id ?? "");
      state.voteCalls.push({ requestId, userId });

      const req = state.requests.find((r) => r.id === requestId);
      if (!req) {
        return new Response(JSON.stringify({ error: "not found" }), { status: 404 });
      }
      const voters = state.votersByRequest.get(requestId)!;
      if (voters.has(userId)) {
        return new Response(
          JSON.stringify({ id: req.id, likes: req.likes, voted: false, already_voted: true }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      voters.add(userId);
      req.likes += 1;
      return new Response(
        JSON.stringify({ id: req.id, likes: req.likes, voted: true, already_voted: false }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }

    if (method === "POST" && url.endsWith("/hooks/breakpoint")) {
      const payload = JSON.parse(String(initReq?.body ?? "{}"));
      state.createdSources.push(payload);
      return new Response(
        JSON.stringify({ id: `SRC-BP-00${state.createdSources.length}`, deep_links: {} }),
        { status: 201, headers: { "Content-Type": "application/json" } },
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
  localStorage.clear();
  sessionStorage.clear();
  document.body.innerHTML = "";
  document.getElementById("spec-editor-sdk-host")?.remove();
});

describe("COM-3004 suggest_matching_requests", () => {
  it("lists both requests with votes, offers matching suggestion when typing, votes once per user, and creates no new source", async () => {
    document.body.innerHTML = `<main data-spec-id="SCR-001"><button id="target">Go</button></main>`;
    const { state, fetchMock } = createMockBackend([
      { id: "SRC-BP-101", title: "Export invoice as PDF", state: "asked", likes: 5, app: "acme-shop" },
      { id: "SRC-BP-102", title: "Dark mode for dashboard", state: "in work", likes: 2, app: "acme-shop" },
    ]);
    vi.stubGlobal("fetch", fetchMock);

    const sdk = init({
      endpoint: "https://feedback.acme.test",
      token: "tok-owner",
      app: "acme-shop",
      userId: "user-alice",
      successToastMs: 0,
    });

    try {
      await sdk.openFeedbackPanel();
      const shadow = getShadow();

      // Both existing requests of other users are listed with their vote counts.
      const rows = Array.from(shadow.querySelectorAll<HTMLElement>("[data-request-id]"));
      expect(rows).toHaveLength(2);
      expect(rows[0].getAttribute("data-request-id")).toBe("SRC-BP-101");
      expect(rows[0].textContent).toContain("Export invoice as PDF");
      expect(rows[0].querySelector('[data-votes-for="SRC-BP-101"]')?.textContent).toBe("5");
      expect(rows[1].getAttribute("data-request-id")).toBe("SRC-BP-102");
      expect(rows[1].textContent).toContain("Dark mode for dashboard");
      expect(rows[1].querySelector('[data-votes-for="SRC-BP-102"]')?.textContent).toBe("2");

      // Open «Add your own» form.
      const addOwnBtn = shadow.querySelector<HTMLButtonElement>('[data-action="add-your-own"]');
      expect(addOwnBtn).toBeTruthy();
      addOwnBtn!.click();
      await flushMicrotasks();

      // Type text close to the first request.
      const input = shadow.querySelector<HTMLInputElement>('input[aria-label="Breakpoint note"]');
      expect(input).toBeTruthy();
      input!.value = "exporting invoice to pdf";
      input!.dispatchEvent(new Event("input", { bubbles: true }));
      await flushMicrotasks();

      // Only the matching request is offered as a suggestion, with its vote count.
      const suggestions = Array.from(shadow.querySelectorAll<HTMLElement>("[data-suggestion-id]"));
      expect(suggestions).toHaveLength(1);
      expect(suggestions[0].getAttribute("data-suggestion-id")).toBe("SRC-BP-101");
      expect(suggestions[0].textContent).toContain("Export invoice as PDF");
      expect(suggestions[0].querySelector('[data-votes-for="SRC-BP-101"]')?.textContent).toBe("5");

      // Vote for the suggested request instead of submitting a new one.
      const voteBtn = suggestions[0].querySelector<HTMLButtonElement>('[data-vote-id="SRC-BP-101"]');
      expect(voteBtn).toBeTruthy();
      voteBtn!.click();
      await flushMicrotasks();

      // Vote is recorded once for user-alice, form is closed/cancelled, and no new source is created.
      expect(state.requests.find((r) => r.id === "SRC-BP-101")?.likes).toBe(6);
      expect(state.voteCalls).toEqual([{ requestId: "SRC-BP-101", userId: "user-alice" }]);
      expect(state.createdSources).toHaveLength(0);
      const toast = shadow.querySelector<HTMLElement>(".toast");
      expect(toast?.hidden).toBe(true);

      // Repeat vote by the same user does not increase the vote count.
      const secondVote = await sdk.voteRequest("SRC-BP-101");
      expect(secondVote).toEqual({
        id: "SRC-BP-101",
        likes: 6,
        voted: false,
        already_voted: true,
      });
      expect(state.requests.find((r) => r.id === "SRC-BP-101")?.likes).toBe(6);
      expect(state.createdSources).toHaveLength(0);
    } finally {
      sdk.destroy();
    }

    // A different user can still vote once for the same request.
    const sdkBob = init({
      endpoint: "https://feedback.acme.test",
      token: "tok-owner",
      app: "acme-shop",
      userId: "user-bob",
      successToastMs: 0,
    });
    try {
      const bobVote = await sdkBob.voteRequest("SRC-BP-101");
      expect(bobVote).toEqual({
        id: "SRC-BP-101",
        likes: 7,
        voted: true,
        already_voted: false,
      });
      expect(state.requests.find((r) => r.id === "SRC-BP-101")?.likes).toBe(7);
      expect(state.createdSources).toHaveLength(0);
    } finally {
      sdkBob.destroy();
    }
  });

  it("allows submitting a new request when the user does not vote for a suggestion", async () => {
    document.body.innerHTML = `<main data-spec-id="SCR-001"><button id="target">Go</button></main>`;
    const { state, fetchMock } = createMockBackend([
      { id: "SRC-BP-101", title: "Export invoice as PDF", state: "asked", likes: 5, app: "acme-shop" },
    ]);
    vi.stubGlobal("fetch", fetchMock);

    const sdk = init({
      endpoint: "https://feedback.acme.test",
      token: "tok-owner",
      app: "acme-shop",
      userId: "user-alice",
      successToastMs: 0,
    });

    try {
      await sdk.openFeedbackPanel();
      const shadow = getShadow();
      shadow.querySelector<HTMLButtonElement>('[data-action="add-your-own"]')!.click();
      await flushMicrotasks();

      const input = shadow.querySelector<HTMLInputElement>('input[aria-label="Breakpoint note"]')!;
      input.value = "Add keyboard shortcuts for navigation";
      input.dispatchEvent(new Event("input", { bubbles: true }));
      await flushMicrotasks();

      // Unrelated text produces no suggestions.
      expect(shadow.querySelectorAll("[data-suggestion-id]")).toHaveLength(0);

      // Submitting creates a new source.
      const submitBtn = Array.from(shadow.querySelectorAll("button")).find((b) => b.textContent === "Submit");
      expect(submitBtn).toBeTruthy();
      submitBtn!.click();
      await flushMicrotasks();

      expect(state.createdSources).toHaveLength(1);
    } finally {
      sdk.destroy();
    }
  });
});
