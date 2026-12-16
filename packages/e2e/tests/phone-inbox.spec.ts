import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { readPorts } from "./helpers.js";

/**
 * WID-164 — phone-width Owner Inbox single-column flow: open Owner Inbox through
 * the existing navigation entry point, read one open question with its evidence
 * links (element & source links via WID-110, Discuss via CON-045), and answer it
 * with the same choices as on desktop without panels covering one another.
 *
 * @implements WID-164
 */
const PHONE_VIEWPORT = { width: 390, height: 844 };
const STAMP = "2026-01-01T10:00:00.000Z";

interface StubQuestion {
  id: string;
  title: string;
  firstLine: string;
  fullText: string;
  source: string;
  element_ids: string[];
  agent: string;
  options: string[];
  free_text_allowed?: boolean;
  status: "open" | "answered";
  audience: "owner";
  timestamp: string;
  answer?: string;
}

function makeInitialQuestions(): StubQuestion[] {
  return [
    {
      id: "Q-PHONE-1",
      title: "Retry checkout timeout on MOD-1",
      firstLine: "Should checkout in MOD-1 retry once on a timeout (evidence: SRC-BUG-1)?",
      fullText:
        "Should checkout in MOD-1 retry once on a timeout (evidence: SRC-BUG-1)?\n" +
        "Evidence links: review MOD-1 and source SRC-BUG-1 before choosing how to proceed.",
      source: "MOD-1",
      element_ids: ["MOD-1", "SRC-BUG-1"],
      agent: "analyst",
      options: ["accept", "retry", "not_a_bug"],
      free_text_allowed: true,
      status: "open",
      audience: "owner",
      timestamp: STAMP,
    },
    {
      id: "Q-PHONE-2",
      title: "Confirm refund cap for MOD-1",
      firstLine: "Keep the single-retry refund cap on MOD-1?",
      fullText: "Keep the single-retry refund cap on MOD-1?",
      source: "MOD-1",
      element_ids: ["MOD-1"],
      agent: "analyst",
      options: ["yes", "no"],
      free_text_allowed: false,
      status: "open",
      audience: "owner",
      timestamp: STAMP,
    },
  ];
}

async function stubPhoneInboxMcp(page: Page) {
  const questions = makeInitialQuestions();
  const answered: Array<{ question_id?: string; answer?: string }> = [];

  await page.exposeFunction("__stubPhoneInboxMcp", (rawBody: string): string | null => {
    let body: { id?: number; method?: string; params?: { name?: string; arguments?: Record<string, unknown> } } | undefined;
    try {
      body = JSON.parse(rawBody);
    } catch {
      body = undefined;
    }
    if (body?.method !== "tools/call") return null;
    const name = body.params?.name;
    const args = body.params?.arguments ?? {};

    let payload: unknown;
    if (name === "inbox") {
      const openOwner = questions.filter((q) => q.status === "open").length;
      payload = {
        open_count: openOwner,
        open_count_owner: openOwner,
        open_count_team: 0,
        questions: questions.map((q) => ({
          id: q.id,
          title: q.title,
          question: q.firstLine,
          truncated: q.fullText !== q.firstLine,
          source: q.source,
          element_ids: q.element_ids,
          agent: q.agent,
          options: q.options,
          free_text_allowed: q.free_text_allowed === true,
          status: q.status,
          audience: q.audience,
          timestamp: q.timestamp,
        })),
      };
    } else if (name === "get_question") {
      const q = questions.find((item) => item.id === String(args.question_id));
      if (!q) return null;
      payload = {
        status: "ok",
        question: {
          id: q.id,
          question: q.fullText,
          options: q.options,
          answer: q.answer,
          status: q.status,
          context: {},
        },
      };
    } else if (name === "answer_question") {
      const qid = String(args.question_id ?? "");
      const ans = String(args.answer ?? "");
      answered.push({ question_id: qid, answer: ans });
      const q = questions.find((item) => item.id === qid);
      if (q) {
        q.status = "answered";
        q.answer = ans;
      }
      payload = { status: "ok" };
    } else if (name === "gate_status") {
      payload = { pending: [] };
    } else if (name === "projection_get" && args.key === "delivery_state") {
      payload = { state: {} };
    } else if (name === "kpi_values") {
      payload = { kpi_values: {} };
    } else if (name === "pipeline_status") {
      payload = { engine_running: false, roles: {}, lifecycle: { state: "running" } };
    } else {
      return null;
    }

    return JSON.stringify({
      jsonrpc: "2.0",
      id: body.id,
      result: { content: [{ type: "text", text: JSON.stringify(payload) }] },
    });
  });

  await page.addInitScript(() => {
    localStorage.setItem("theme", "light");
    const win = window as unknown as { __stubPhoneInboxMcp: (rawBody: string) => Promise<string | null> };
    const realFetch = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      if (init?.method === "POST" && /\/mcp(?:\?|$)/.test(url) && typeof init.body === "string") {
        const reply = await win.__stubPhoneInboxMcp(init.body);
        if (reply !== null) {
          return new Response(reply, { status: 200, headers: { "Content-Type": "application/json" } });
        }
      }
      return realFetch(input, init);
    };
  });

  return { answered };
}

/**
 * Verifies phone-width layout invariants: zero horizontal page overflow,
 * no overlapping sibling panels, and every visible control in the scope is
 * reachable at its visible center via `document.elementFromPoint`.
 *
 * @implements WID-164
 */
async function auditPhoneLayout(page: Page, scopeSelector: string): Promise<string[]> {
  return page.evaluate((selector) => {
    const problems: string[] = [];
    const intersects = (a: DOMRect, b: DOMRect) =>
      Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1 &&
      Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1;

    if (document.documentElement.scrollWidth > innerWidth + 1) {
      problems.push(`horizontal overflow: ${document.documentElement.scrollWidth}px > ${innerWidth}px`);
    }

    const panelSelectors = [
      ".panel-left",
      ".slim-toolbar",
      ".panel-center",
      ".view-card-slot",
      ".panel-right",
      ".owner-inbox-screen-list",
      ".owner-inbox-phone-detail",
    ];
    const panels: Array<{ el: Element; rect: DOMRect; name: string }> = [];
    for (const el of document.querySelectorAll(panelSelectors.join(", "))) {
      if (!(el instanceof HTMLElement)) continue;
      const st = getComputedStyle(el);
      if (st.display === "none" || st.visibility !== "visible") continue;
      const rect = el.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) continue;
      panels.push({ el, rect, name: el.className.split(/\s+/)[0] || el.tagName.toLowerCase() });
    }
    for (let i = 0; i < panels.length; i++) {
      for (let j = i + 1; j < panels.length; j++) {
        const a = panels[i];
        const b = panels[j];
        if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
        if (intersects(a.rect, b.rect)) {
          problems.push(`panel overlap: ${a.name} covers ${b.name}`);
        }
      }
    }

    const scope = document.querySelector(selector);
    if (!scope) {
      problems.push(`missing scope: ${selector}`);
      return problems;
    }
    for (const el of scope.querySelectorAll<HTMLElement>("button, a[href], [data-testid='element-link']")) {
      const st = getComputedStyle(el);
      if (st.display === "none" || st.visibility !== "visible") continue;
      const r = el.getBoundingClientRect();
      if (r.width <= 1 || r.height <= 1) continue;
      if (r.right < 0 || r.left > innerWidth || r.bottom < 0 || r.top > innerHeight) continue;
      const cx = Math.max(r.left, 0) + (Math.min(r.right, innerWidth) - Math.max(r.left, 0)) / 2;
      const cy = Math.max(r.top, 0) + (Math.min(r.bottom, innerHeight) - Math.max(r.top, 0)) / 2;
      const hit = document.elementFromPoint(cx, cy);
      if (!hit || !(hit === el || el.contains(hit) || hit.contains(el))) {
        problems.push(`control covered: ${(el.textContent ?? "").trim().slice(0, 32)} covered by ${hit?.tagName ?? "none"}`);
      }
    }

    return problems;
  }, scopeSelector);
}

function phoneScreenshotMasks(page: Page) {
  return [
    page.locator('[data-testid="pipeline-indicator"]'),
    page.locator(".toolbar-update-reason, .toolbar-btn-action"),
    page.locator('[data-testid="inbox-row-wait"]'),
    page.locator('[data-testid="inbox-row-date"]'),
    page.locator(".ui-date-input"),
  ];
}

async function settleVisuals(page: Page): Promise<void> {
  await page.evaluate(async () => {
    await document.fonts.ready;
    await new Promise<void>((r) => requestAnimationFrame(() => requestAnimationFrame(() => r())));
  });
  await page.mouse.move(0, 0);
}

async function openPhoneInboxByUrl(page: Page): Promise<void> {
  const { baseUrl, mcpPort } = readPorts();
  await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${mcpPort};`);
  await page.goto(`${baseUrl}?view=inbox`, { waitUntil: "load" });
  await page.waitForFunction(
    () => (window as unknown as { __specEditor?: { plugins?: { status?: string } } }).__specEditor?.plugins?.status === "ready",
  );
  await expect(page.locator('[data-spec-id="WID-164"]')).toBeVisible();
}

test.describe("WID-164 phone-width Owner Inbox @phone-inbox", () => {
  test("opens Inbox via navigation, reads one question with evidence links and desktop choices, and answers without reload @phone-inbox", async ({ page }, testInfo) => {
    const errors: string[] = [];
    page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
    page.on("pageerror", (err) => errors.push(err.message));

    await page.setViewportSize(PHONE_VIEWPORT);
    const { answered } = await stubPhoneInboxMcp(page);

    // Open through existing Inbox entry point (WID-082, CON-104) from another screen.
    const { baseUrl, mcpPort } = readPorts();
    await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${mcpPort};`);
    await page.goto(`${baseUrl}?time=design&media=text`, { waitUntil: "load" });
    await page.waitForFunction(
      () => (window as unknown as { __specEditor?: { plugins?: { status?: string } } }).__specEditor?.plugins?.status === "ready",
    );

    const drawerToggle = page.locator(".sidebar-drawer-toggle");
    await expect(drawerToggle).toBeVisible();
    await drawerToggle.click();

    const inboxTile = page.getByTestId("axis-inbox-tile");
    if (!(await inboxTile.isVisible())) {
      await page.getByTestId("axis-path").click();
    }
    await expect(inboxTile).toBeVisible();
    await expect(inboxTile).toContainText("2");
    await inboxTile.click();
    // Close the navigation drawer to view the single-column Owner Inbox.
    await page.locator(".sidebar-drawer-toggle").click();

    const phoneInbox = page.locator('[data-spec-id="WID-164"]');
    await expect(phoneInbox).toBeVisible();
    await expect(page.locator(".panel-right")).toHaveCount(0);

    const row1 = page.locator('.owner-inbox-screen-row[data-question-id="Q-PHONE-1"]');
    const row2 = page.locator('.owner-inbox-screen-row[data-question-id="Q-PHONE-2"]');
    await expect(row1).toBeVisible();
    await expect(row2).toBeVisible();

    expect(await auditPhoneLayout(page, '[data-spec-id="WID-164"]')).toEqual([]);
    await settleVisuals(page);

    const listShotPath = testInfo.outputPath("phone-inbox-list.png");
    await page.screenshot({ path: listShotPath, animations: "disabled" });
    await testInfo.attach("phone-inbox-list", { path: listShotPath, contentType: "image/png" });
    await expect(page).toHaveScreenshot("phone-inbox-list.png", {
      animations: "disabled",
      maxDiffPixelRatio: 0.05,
      mask: phoneScreenshotMasks(page),
    });

    // Open Q-PHONE-1 into the single-column detail view (no RightDetailPanel overlap).
    await row1.locator(".owner-inbox-screen-row-title").click();

    const detail = page.getByTestId("phone-inbox-detail");
    const panel = detail.locator('.inbox-details-panel[data-spec-id="WID-047"]');
    await expect(detail).toBeVisible();
    await expect(panel).toBeVisible();
    await expect(page.locator(".panel-right")).toHaveCount(0);
    await expect(page.locator(".owner-inbox-screen-list")).toHaveCount(0);

    // Full question text loaded via get_question, with evidence links (WID-110 ElementTicker + element link)
    // and the same desktop answer choices (WID-045, CON-064, CON-045).
    await expect(panel.locator(".inbox-details-panel-text")).toContainText(
      "Evidence links: review MOD-1 and source SRC-BUG-1 before choosing how to proceed.",
    );
    const tickers = panel.locator('[data-testid="element-link"]');
    await expect(tickers.filter({ hasText: "MOD-1" }).first()).toBeVisible();
    await expect(tickers.filter({ hasText: "SRC-BUG-1" }).first()).toBeVisible();
    await expect(panel.locator("a.inbox-details-panel-element")).toHaveText("MOD-1");
    await expect(panel.locator(".inbox-details-panel-source")).toHaveText("analyst");

    for (const label of ["Discuss", "Accept as is", "Retry analysis", "Not a bug", "Other…"]) {
      await expect(panel.getByRole("button", { name: label, exact: true })).toBeVisible();
    }

    expect(await auditPhoneLayout(page, '[data-testid="phone-inbox-detail"]')).toEqual([]);
    await settleVisuals(page);

    const detailShotPath = testInfo.outputPath("phone-inbox-detail.png");
    await page.screenshot({ path: detailShotPath, animations: "disabled" });
    await testInfo.attach("phone-inbox-detail", { path: detailShotPath, contentType: "image/png" });
    await expect(page).toHaveScreenshot("phone-inbox-detail.png", {
      animations: "disabled",
      maxDiffPixelRatio: 0.05,
      mask: phoneScreenshotMasks(page),
    });

    // Back returns to the single-column list while preserving row selection.
    await page.getByTestId("phone-inbox-back").click();
    await expect(detail).toHaveCount(0);
    await expect(row1).toHaveAttribute("aria-selected", "true");

    // Re-open Q-PHONE-1 and submit an answer choice through the shared flow (WID-045).
    await row1.locator(".owner-inbox-screen-row-title").click();
    await expect(panel).toBeVisible();
    await panel.getByRole("button", { name: "Retry analysis", exact: true }).click();

    // Answered row leaves the open list without page reload; remaining question stays visible.
    await expect(detail).toHaveCount(0);
    await expect(row1).toHaveCount(0);
    await expect(row2).toBeVisible();
    expect(answered).toEqual([{ question_id: "Q-PHONE-1", answer: "retry" }]);
    expect(errors).toEqual([]);
  });

  test("evidence links and Discuss open the linked element and Discuss thread from phone detail @phone-inbox", async ({ page }) => {
    const errors: string[] = [];
    page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
    page.on("pageerror", (err) => errors.push(err.message));

    await page.setViewportSize(PHONE_VIEWPORT);
    await stubPhoneInboxMcp(page);

    await openPhoneInboxByUrl(page);
    const row1 = page.locator('.owner-inbox-screen-row[data-question-id="Q-PHONE-1"]');
    await expect(row1).toBeVisible();

    // 1. Open question detail and tap the source evidence link (WID-110 ElementTicker).
    await row1.locator(".owner-inbox-screen-row-title").click();
    const panel = page.locator('[data-testid="phone-inbox-detail"] .inbox-details-panel');
    await expect(panel).toBeVisible();
    const sourceTicker = panel.locator('[data-testid="element-link"]', { hasText: "SRC-BUG-1" }).first();
    await expect(sourceTicker).toBeVisible();
    await sourceTicker.click();
    await expect(page).toHaveURL(/element=SRC-BUG-1/);
    await expect(page.getByTestId("element-design-text")).toBeVisible();

    // 2. Return to Inbox, open Q-PHONE-1, and tap Discuss (CON-045) to open MOD-1's Discuss thread.
    await openPhoneInboxByUrl(page);
    await expect(row1).toBeVisible();
    await row1.locator(".owner-inbox-screen-row-title").click();
    await expect(panel).toBeVisible();
    await panel.getByRole("button", { name: "Discuss", exact: true }).click();
    await expect(page).toHaveURL(/element=MOD-1/);
    const chat = page.getByTestId("element-design-text").getByTestId("element-chat");
    await expect(chat).toBeVisible();
    await expect(chat.getByTestId("element-chat-user")).toContainText(
      "Evidence links: review MOD-1 and source SRC-BUG-1 before choosing how to proceed.",
    );
    expect(errors).toEqual([]);
  });
});
