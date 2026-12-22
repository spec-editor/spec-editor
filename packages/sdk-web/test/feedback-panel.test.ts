// @implements COM-3003
// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { init } from "../src/sdk.ts";
import { SdkUi } from "../src/ui.ts";
import type { FeedbackRequestItem } from "../src/types.ts";

interface PanelMockOptions {
  requests: FeedbackRequestItem[];
  requestListEnabled?: boolean;
  voteEnabled?: boolean;
}

function createPanelBackend(options: PanelMockOptions) {
  const requests = options.requests.map((r) => ({ ...r }));
  const votersByRequest = new Map(requests.map((r) => [r.id, new Set<string>()]));
  const voteCalls: Array<{ requestId: string; userId: string }> = [];
  const listEnabled = options.requestListEnabled ?? false;
  const voteEnabled = options.voteEnabled ?? false;

  const fetchMock = vi.fn(async (input: string | URL | Request, initReq?: RequestInit) => {
    const url = String(input);
    const method = (initReq?.method ?? "GET").toUpperCase();

    if (method === "GET" && url.includes("/hooks/breakpoint/requests")) {
      if (!listEnabled) {
        return new Response(JSON.stringify({ error: "request list is disabled" }), {
          status: 403,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ requests, vote_enabled: voteEnabled }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }

    const voteMatch = url.match(/\/hooks\/breakpoint\/requests\/([^/]+)\/vote$/);
    if (method === "POST" && voteMatch) {
      if (!voteEnabled) {
        return new Response(JSON.stringify({ error: "voting is disabled" }), {
          status: 403,
          headers: { "Content-Type": "application/json" },
        });
      }
      const requestId = decodeURIComponent(voteMatch[1]);
      const body = JSON.parse(String(initReq?.body ?? "{}")) as { user_id?: string };
      const userId = String(body.user_id ?? "");
      voteCalls.push({ requestId, userId });

      const req = requests.find((r) => r.id === requestId);
      if (!req) {
        return new Response(JSON.stringify({ error: "not found" }), { status: 404 });
      }
      const voters = votersByRequest.get(requestId)!;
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

    return new Response(JSON.stringify({ error: "not found" }), { status: 404 });
  });

  return { requests, voteCalls, fetchMock };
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

describe("COM-3003 open_feedback_panel", () => {
  it("pressing the small widget button opens the request list ordered by likes with states, Like button, finished metrics, no price, and Add your own below", async () => {
    document.body.innerHTML = `<main data-spec-id="SCR-001"><p>Customer app</p></main>`;
    const { requests, voteCalls, fetchMock } = createPanelBackend({
      requestListEnabled: true,
      voteEnabled: true,
      requests: [
        {
          id: "SRC-BP-201",
          title: "CSV export for orders",
          state: "asked",
          likes: 2,
          app: "acme-shop",
        },
        {
          id: "SRC-BP-202",
          title: "One-click invoice PDF",
          state: "done",
          likes: 9,
          app: "acme-shop",
          elapsed_seconds: 5400,
          pipeline_cost_usd: 1.45,
        },
        {
          id: "SRC-BP-203",
          title: "Bulk tag editor",
          state: "in work",
          likes: 5,
          app: "acme-shop",
        },
      ],
    });
    vi.stubGlobal("fetch", fetchMock);

    const sdk = init({
      endpoint: "https://feedback.acme.test",
      token: "tok-owner",
      app: "acme-shop",
      userId: "user-alice",
      requestListEnabled: true,
      voteEnabled: true,
      successToastMs: 0,
    });

    try {
      const shadow = getShadow();
      const fab = shadow.querySelector<HTMLButtonElement>("button.fab");
      expect(fab).toBeTruthy();
      expect(fab!.hidden).toBe(false);

      // Pressing the small widget button opens the feedback panel.
      fab!.click();
      await flushMicrotasks();

      const panel = shadow.querySelector<HTMLElement>('[data-panel="feedback-requests"]');
      expect(panel).toBeTruthy();
      expect(panel!.hidden).toBe(false);

      // List is ordered by likes descending: 9 (done), 5 (in work), 2 (asked).
      const list = panel!.querySelector<HTMLElement>('[data-request-list="true"]');
      expect(list).toBeTruthy();
      const rows = Array.from(list!.querySelectorAll<HTMLElement>("[data-request-id]"));
      expect(rows.map((r) => r.getAttribute("data-request-id"))).toEqual([
        "SRC-BP-202",
        "SRC-BP-203",
        "SRC-BP-201",
      ]);

      // States are displayed on each request.
      expect(rows[0].querySelector('[data-request-state]')?.textContent).toBe("done");
      expect(rows[1].querySelector('[data-request-state]')?.textContent).toBe("in work");
      expect(rows[2].querySelector('[data-request-state]')?.textContent).toBe("asked");

      // Done item displays elapsed time and pipeline cost; unfinished items do not.
      expect(rows[0].querySelector('[data-elapsed-for="SRC-BP-202"]')?.textContent).toContain("1h 30m");
      expect(rows[0].querySelector('[data-cost-for="SRC-BP-202"]')?.textContent).toContain("$1.45");
      expect(rows[1].querySelector("[data-request-metrics]")).toBeNull();
      expect(rows[2].querySelector("[data-request-metrics]")).toBeNull();

      // No price is shown on any request.
      expect((panel!.textContent ?? "").toLowerCase()).not.toContain("price");

      // Like button records one vote per user and disables itself after voting.
      const likeBtn = rows[2].querySelector<HTMLButtonElement>('[data-vote-id="SRC-BP-201"]');
      expect(likeBtn).toBeTruthy();
      expect(likeBtn!.textContent).toBe("Like");
      expect(likeBtn!.disabled).toBe(false);
      likeBtn!.click();
      await flushMicrotasks();

      expect(voteCalls).toEqual([{ requestId: "SRC-BP-201", userId: "user-alice" }]);
      expect(rows[2].querySelector('[data-votes-for="SRC-BP-201"]')?.textContent).toBe("3");
      expect(likeBtn!.textContent).toBe("Voted");
      expect(likeBtn!.disabled).toBe(true);
      expect(requests.find((r) => r.id === "SRC-BP-201")?.likes).toBe(3);

      // Repeat vote click does not send a second vote.
      likeBtn!.click();
      await flushMicrotasks();
      expect(voteCalls).toHaveLength(1);

      // Below the list is one «Add your own» item that opens the form for a new request.
      const addOwnBtn = panel!.querySelector<HTMLButtonElement>('[data-action="add-your-own"]');
      expect(addOwnBtn).toBeTruthy();
      expect(addOwnBtn!.textContent).toBe("Add your own");
      expect(list!.compareDocumentPosition(addOwnBtn!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

      addOwnBtn!.click();
      await flushMicrotasks();
      const noteInput = shadow.querySelector<HTMLInputElement>('input[aria-label="Breakpoint note"]');
      expect(noteInput).toBeTruthy();
    } finally {
      sdk.destroy();
    }
  });

  it("keeps request list and Vote hidden when off by default", async () => {
    document.body.innerHTML = `<main data-spec-id="SCR-001"><p>Customer app</p></main>`;
    const { fetchMock } = createPanelBackend({
      // Both toggles left off (the default).
      requests: [
        { id: "SRC-BP-301", title: "Hidden request", state: "asked", likes: 4, app: "acme-shop" },
      ],
    });
    vi.stubGlobal("fetch", fetchMock);

    const sdk = init({
      endpoint: "https://feedback.acme.test",
      token: "tok-owner",
      app: "acme-shop",
      successToastMs: 0,
    });

    try {
      const shadow = getShadow();
      const fab = shadow.querySelector<HTMLButtonElement>("button.fab")!;
      fab.click();
      await flushMicrotasks();

      const panel = shadow.querySelector<HTMLElement>('[data-panel="feedback-requests"]');
      expect(panel).toBeTruthy();
      expect(panel!.querySelector('[data-request-list="true"]')).toBeNull();
      expect(panel!.querySelectorAll("[data-request-id]")).toHaveLength(0);
      expect(panel!.querySelectorAll("[data-vote-id]")).toHaveLength(0);
      // «Add your own» stays available even when the list is off.
      expect(panel!.querySelector('[data-action="add-your-own"]')).toBeTruthy();
    } finally {
      sdk.destroy();
    }
  });

  it("keeps Vote buttons hidden when request list is on but Vote is left off", async () => {
    document.body.innerHTML = `<main data-spec-id="SCR-001"><p>Customer app</p></main>`;
    const { fetchMock } = createPanelBackend({
      requestListEnabled: true,
      voteEnabled: false,
      requests: [
        {
          id: "SRC-BP-401",
          title: "Keyboard shortcuts",
          state: "done",
          likes: 3,
          app: "acme-shop",
          elapsed_seconds: 120,
          pipeline_cost_usd: 0.25,
        },
      ],
    });
    vi.stubGlobal("fetch", fetchMock);

    const sdk = init({
      endpoint: "https://feedback.acme.test",
      token: "tok-owner",
      app: "acme-shop",
      requestListEnabled: true,
      successToastMs: 0,
    });

    try {
      const shadow = getShadow();
      shadow.querySelector<HTMLButtonElement>("button.fab")!.click();
      await flushMicrotasks();

      const panel = shadow.querySelector<HTMLElement>('[data-panel="feedback-requests"]')!;
      expect(panel.querySelector('[data-request-list="true"]')).toBeTruthy();
      expect(panel.querySelectorAll("[data-request-id]")).toHaveLength(1);
      expect(panel.querySelectorAll("[data-vote-id]")).toHaveLength(0);
      expect(panel.querySelector('[data-elapsed-for="SRC-BP-401"]')?.textContent).toContain("2m");
      expect(panel.querySelector('[data-cost-for="SRC-BP-401"]')?.textContent).toContain("$0.25");
    } finally {
      sdk.destroy();
    }
  });

  it("SdkUi.showFeedbackPanel defaults both list and Vote to hidden when omitted", () => {
    const ui = new SdkUi(document, { showButton: true, onButtonToggle: () => {} });
    try {
      ui.showFeedbackPanel({
        requests: [
          { id: "SRC-BP-501", title: "Default hidden", state: "asked", likes: 1 },
        ],
        onAddOwn: () => {},
      });
      const shadow = getShadow();
      expect(shadow.querySelector('[data-request-list="true"]')).toBeNull();
      expect(shadow.querySelectorAll("[data-vote-id]")).toHaveLength(0);
      expect(shadow.querySelector('[data-action="add-your-own"]')).toBeTruthy();
    } finally {
      ui.destroy();
    }
  });

  it("allows authenticated users to vote (+1) by clicking the list row, and blocks voting while hiding trailing 0 for unauthenticated users", async () => {
    document.body.innerHTML = `<main data-spec-id="SCR-001"><p>Customer app</p></main>`;
    const { requests, voteCalls, fetchMock } = createPanelBackend({
      requestListEnabled: true,
      voteEnabled: true,
      requests: [
        { id: "SRC-BP-601", title: "Row-click vote target", state: "asked", likes: 0, app: "acme-shop" },
      ],
    });
    vi.stubGlobal("fetch", fetchMock);

    // Unauthenticated user (no userId / reporter): voting disabled, no trailing 0.
    const anonSdk = init({
      endpoint: "https://feedback.acme.test",
      token: "tok-owner",
      app: "acme-shop",
      requestListEnabled: true,
      voteEnabled: true,
      successToastMs: 0,
    });
    try {
      const shadow = getShadow();
      shadow.querySelector<HTMLButtonElement>("button.fab")!.click();
      await flushMicrotasks();

      const row = shadow.querySelector<HTMLElement>('[data-request-id="SRC-BP-601"]')!;
      expect(row.classList.contains("votable")).toBe(false);
      expect(row.querySelector('[data-vote-id="SRC-BP-601"]')).toBeNull();
      expect(row.querySelector('[data-votes-for="SRC-BP-601"]')).toBeNull();
      row.click();
      await flushMicrotasks();
      expect(voteCalls).toHaveLength(0);
      expect(requests[0].likes).toBe(0);
    } finally {
      anonSdk.destroy();
    }

    // Authenticated user: clicking directly on the row casts +1 vote.
    const authSdk = init({
      endpoint: "https://feedback.acme.test",
      token: "tok-owner",
      app: "acme-shop",
      userId: "user-bob",
      requestListEnabled: true,
      voteEnabled: true,
      successToastMs: 0,
    });
    try {
      const shadow = getShadow();
      shadow.querySelector<HTMLButtonElement>("button.fab")!.click();
      await flushMicrotasks();

      const row = shadow.querySelector<HTMLElement>('[data-request-id="SRC-BP-601"]')!;
      expect(row.classList.contains("votable")).toBe(true);
      expect(row.querySelector('[data-votes-for="SRC-BP-601"]')?.textContent).toBe("0");
      row.click();
      await flushMicrotasks();

      expect(voteCalls).toEqual([{ requestId: "SRC-BP-601", userId: "user-bob" }]);
      expect(row.querySelector('[data-votes-for="SRC-BP-601"]')?.textContent).toBe("1");
      expect(row.classList.contains("votable")).toBe(false);
      expect(row.getAttribute("data-voted")).toBe("true");
      expect(row.querySelector<HTMLButtonElement>('[data-vote-id="SRC-BP-601"]')?.disabled).toBe(true);
    } finally {
      authSdk.destroy();
    }
  });
});
