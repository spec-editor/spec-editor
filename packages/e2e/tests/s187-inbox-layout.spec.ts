import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { readPorts } from "./helpers.js";

/**
 * S187 — Inbox list/detail layout (REQ-187): columns aligned, id never wraps,
 * long titles truncated with a tooltip, row actions reachable with a row
 * open, each action shown once, nothing outside the Inbox root box.
 *
 * @implements REQ-187
 * @implements REQ-188
 */
const STAMP = "2026-01-01T10:00:00.000Z";
const LONG = "[team:delivery] " + "A very long question title that must be truncated in the row ".repeat(4);
const rows = [1, 2, 3].map((i) => ({
  id: `Q-S187-${i}`,
  question: LONG,
  title: LONG,
  status: "open",
  audience: "team",
  agent: "analyst",
  options: ["accept", "retry"],
  timestamp: STAMP,
}));

async function stubInbox(page: Page): Promise<void> {
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "inbox") return route.continue();
    const answer = { open_count: 3, open_count_owner: 0, open_count_team: 3, questions: rows };
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify(answer) }] } }),
    });
  });
}

for (const theme of ["light", "dark"] as const) {
  for (const width of [1100, 1440]) {
    test(`S187 Inbox layout holds at ${width} ${theme} @inbox-layout`, async ({ page }, testInfo) => {
      await page.setViewportSize({ width, height: 800 });
      await page.emulateMedia({ colorScheme: theme });
      await stubInbox(page);
      const { baseUrl, mcpPort } = readPorts();
      await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${mcpPort};`);
      await page.goto(`${baseUrl}?time=run&media=text&view=inbox`, { waitUntil: "load" });
      const view = page.locator('[data-testid="view-inbox"]');
      await expect(view).toBeVisible();
      await page.locator('[data-testid="inbox-team-chip"] input').check();

      const row = (i: number) => page.locator(`.owner-inbox-screen-row[data-question-id="${rows[i].id}"]`);
      await expect(row(0)).toBeVisible();
      await row(0).locator(".owner-inbox-screen-row-main").click({ position: { x: 5, y: 5 } });
      await expect(page.locator(".inbox-details-panel-kind")).toBeVisible();

      // Columns aligned across rows; id on one line; long title truncated with a tooltip.
      const box = async (i: number, cls: string) => (await row(i).locator(cls).first().boundingBox())!;
      for (const cls of [".owner-inbox-screen-row-id", ".owner-inbox-screen-row-title", ".owner-inbox-screen-row-status"]) {
        const a = await box(0, cls);
        const b = await box(1, cls);
        expect(Math.abs(a.x - b.x), `${cls} x`).toBeLessThan(1);
      }
      const id = await box(1, ".owner-inbox-screen-row-id");
      expect(id.height).toBeLessThan(24);
      const title = row(1).locator(".owner-inbox-screen-row-title");
      await expect(title).toHaveAttribute("title", /.+/);
      expect(await title.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(true);

      // Each action shown once: the open row's actions live in the pane only.
      await expect(row(0).locator("button")).toHaveCount(0);
      await expect(page.locator(".inbox-details-panel-action", { hasText: "Accept as is" })).toHaveCount(1);
      await expect(page.getByRole("button", { name: "Accept as is" })).toHaveCount(rows.length);

      // Every action is reachable at its centre.
      for (const loc of [page.locator(".inbox-details-panel-action"), row(1).locator(".owner-inbox-screen-row-action")]) {
        for (let i = 0; i < (await loc.count()); i++) {
          const b = (await loc.nth(i).boundingBox())!;
          const hit = await page.evaluate(
            ([x, y]) => document.elementFromPoint(x, y)?.closest("button")?.textContent ?? null,
            [b.x + b.width / 2, b.y + b.height / 2],
          );
          expect(hit).toBe(await loc.nth(i).textContent());
        }
      }

      // REQ-188: no empty-list artefacts and no heading without content.
      const text = (await view.innerText()).replace(/[ \t]+/g, " ");
      expect(text).not.toMatch(/(?:failing|:)\s*[,·]\s*(?:[,·]|$)|failing:\s*(?:\n|$)|\(\s*\)|\[\s*\]/m);
      const emptyHeadings = await view.locator("h1,h2,h3,h4,h5,h6").evaluateAll((hs) =>
        hs.filter((h) => !h.nextElementSibling || !(h.nextElementSibling as HTMLElement).innerText.trim()).map((h) => h.textContent),
      );
      expect(emptyHeadings).toEqual([]);

      // Nothing outside the Inbox root box.
      const root = (await view.boundingBox())!;
      const outside = await view.evaluate((el, r) => {
        const out: string[] = [];
        el.querySelectorAll("*").forEach((n) => {
          const b = (n as HTMLElement).getBoundingClientRect();
          if (b.width === 0 || b.height === 0) return;
          let p: HTMLElement | null = n.parentElement;
          let clipped = false;
          while (p && p !== el) {
            const o = getComputedStyle(p).overflow;
            if (o !== "visible") clipped = true;
            p = p.parentElement;
          }
          if (clipped) return;
          if (b.right > r.x + r.width + 1 || b.bottom > r.y + r.height + 1) out.push((n as HTMLElement).className.toString());
        });
        return out;
      }, root);
      expect(outside).toEqual([]);
      await testInfo.attach(`inbox-${width}-${theme}`, { body: await view.screenshot(), contentType: "image/png" });
    });
  }
}
