import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView, stubInboxFeed } from "./helpers.js";

/**
 * S70 — Inbox row anatomy (CON-083): a stubbed feed with the team question
 * Q-2309 that delivery raised for CON-071. Its title is the short human
 * title (CON-084) while its raw text still carries the routing and element
 * tags and the plan id. The row has its hooks (data-spec-id,
 * data-question-id), a kind icon, the element id as a link, the question id,
 * a tag-free title, the routing as one chip, its age, the inline answer
 * buttons, and a click on the row opens WID-047.
 *
 * @implements CON-083
 */
const QUESTION = "Q-2309";
const ELEMENT = "CON-071";
const PLAN = "PLAN-CON-071-cef37288";
const TITLE = "CON-071: acceptance keeps failing after 4 rounds — AC-10";

test("S70 Inbox row shows hooks, clean title, routing chip, element link and opens the details @inbox-row-anatomy @inbox-row-chip @inbox-row-clean", async ({
  page,
}) => {
  await page.addInitScript(
    ({ id, element, plan, title }) => {
      const items = [
        {
          id,
          kind: "question",
          title,
          text: `[team:delivery][${element}] acceptance keeps failing: plan ${plan}, after 4 rounds AC-10 still fails`,
          status: "open",
          audience: "team",
          options: ["retry", "refine", "close"],
          timestamp: "2026-01-01T10:00:00.000Z",
          sourceLabel: "delivery-coordinator",
          sourceKind: "agent",
        },
      ];
      let shell: unknown;
      Object.defineProperty(window, "__specEditor", {
        configurable: true,
        get: () => shell,
        set: (value: { api: { registerOwnerInboxSource: (s: () => Promise<unknown[]>) => void } }) => {
          shell = value;
          value.api.registerOwnerInboxSource(async () => items);
        },
      });
    },
    { id: QUESTION, element: ELEMENT, plan: PLAN, title: TITLE },
  );

  await openView(page, "inbox");
  const view = page.locator('[data-testid="view-inbox"]');
  await view.locator('[data-testid="inbox-team-chip"] input').check();

  const row = view.locator(`.owner-inbox-screen-row[data-question-id="${QUESTION}"]`);
  await expect(row).toBeVisible();
  await expect(row.locator(".owner-inbox-screen-row-icon")).toHaveCount(0);
  await expect(row.locator(".owner-inbox-screen-row-id")).toHaveText(QUESTION);
  await expect(row.locator("a.owner-inbox-screen-row-element")).toHaveText(ELEMENT);

  const title = row.locator(".owner-inbox-screen-row-title");
  await expect(title).toHaveText(TITLE);
  await expect(title).not.toContainText("[");
  await expect(title).not.toContainText(PLAN);

  // The same row, routing chip included, is the one the WID-046 view lists.
  await expect(view.locator('.inbox-filter-bar')).toBeVisible();
  const chip = row.locator('.owner-inbox-screen-row-chip');
  await expect(chip).toHaveText("team · delivery");
  await expect(chip).not.toContainText("[");
  await expect(row.locator(".owner-inbox-screen-row-time")).not.toBeEmpty();
  for (const token of ["retry", "refine", "close"]) {
    await expect(row.locator(`button.owner-inbox-screen-row-action[data-tip="${token}"]`)).toBeVisible();
  }

  for (const hook of ["inbox-row-date", "inbox-row-wait", "inbox-row-cost", "inbox-row-feature"]) {
    await expect(row.getByTestId(hook)).toBeVisible();
  }
  await expect(row).toHaveScreenshot("inbox-row-anatomy.png", { mask: [row.getByTestId("inbox-row-wait")] });

  await title.click();
  const panel = page.locator('.inbox-details-panel[data-spec-id="WID-047"]');
  await expect(panel).toContainText(QUESTION);
  await expect(row).toHaveAttribute("aria-selected", "true");
});

test("S70 a question without a short title shows a tag-free first-line title @inbox-title-fallback", async ({ page }) => {
  await page.addInitScript(
    ({ id, element, plan }) => {
      const items = [
        {
          id,
          kind: "question",
          text: `[team:delivery][${element}] acceptance keeps failing, plan ${plan}`,
          status: "open",
          audience: "team",
          options: ["retry", "close"],
          timestamp: "2026-01-01T10:00:00.000Z",
        },
      ];
      let shell: unknown;
      Object.defineProperty(window, "__specEditor", {
        configurable: true,
        get: () => shell,
        set: (value: { api: { registerOwnerInboxSource: (s: () => Promise<unknown[]>) => void } }) => {
          shell = value;
          value.api.registerOwnerInboxSource(async () => items);
        },
      });
    },
    { id: QUESTION, element: ELEMENT, plan: PLAN },
  );

  await openView(page, "inbox");
  const view = page.locator('[data-testid="view-inbox"]');
  await view.locator('[data-testid="inbox-team-chip"] input').check();
  const title = view.locator(`.owner-inbox-screen-row[data-question-id="${QUESTION}"] .owner-inbox-screen-row-title`);
  await expect(title).toBeVisible();
  await expect(title).not.toContainText("[");
  await expect(title).not.toContainText("PLAN-");
});

/**
 * Light and dark screenshots of the Owner Inbox screen (SCR-019) with the
 * stubbed team question listed.
 *
 * @implements SCR-019
 */
for (const theme of ["light", "dark"] as const) {
  test(`S70 Owner Inbox screen screenshot in the ${theme} theme @inbox-screen-${theme}`, async ({ page }) => {
    // Keep the reference's owner row and counters fixed while earlier specs
    // freely answer/create questions in this worker's project.
    await stubInboxFeed(page, {
      open_count: 3, open_count_owner: 1, open_count_team: 2,
      questions: [{
        id: "Q-0001", agent: "analyst", question: "Should checkout retry once on a timeout?",
        options: ["yes", "no"], status: "open", audience: "owner", timestamp: "2026-01-02T10:00:00.000Z",
      }],
    });
    await page.addInitScript((t) => localStorage.setItem("theme", t), theme);
    await page.addInitScript(
      ({ id, element, title }) => {
        const items = [
          {
            id,
            kind: "question",
            title,
            text: `[team:delivery][${element}] acceptance keeps failing`,
            status: "open",
            audience: "team",
            options: ["retry", "refine", "close"],
            timestamp: "2026-01-01T10:00:00.000Z",
            sourceLabel: "delivery-coordinator",
            sourceKind: "agent",
          },
        ];
        let shell: unknown;
        Object.defineProperty(window, "__specEditor", {
          configurable: true,
          get: () => shell,
          set: (value: { api: { registerOwnerInboxSource: (s: () => Promise<unknown[]>) => void } }) => {
            shell = value;
            value.api.registerOwnerInboxSource(async () => items);
          },
        });
      },
      { id: QUESTION, element: ELEMENT, title: TITLE },
    );

    await openView(page, "inbox");
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    const view = page.locator('[data-testid="view-inbox"]');
    await view.locator('[data-testid="inbox-team-chip"] input').check();
    const row = view.locator(`.owner-inbox-screen-row[data-question-id="${QUESTION}"]`);
    await expect(row).toBeVisible();
    await expect(view.locator('.owner-inbox-screen-row')).toHaveCount(2);
    await expect(view.locator('[data-question-id="Q-0001"]')).toContainText("Should checkout retry once on a timeout?");
    // The duty summary's From/To default to the 24 hours ending now, and a
    // datetime-local field is as wide as the value it shows: a run at another
    // time of day shifts the button next to the masked fields by a pixel
    // (SRC-BUG-1221, CON-083#AC-8). Pin the interval the references show,
    // then drop the focus ring the fill leaves.
    await view.getByTestId("duty-summary-since").fill("2026-11-02T17:51");
    const until = view.getByTestId("duty-summary-until");
    await until.fill("2026-11-03T17:51");
    await until.blur();
    await expect(view).toHaveScreenshot(`inbox-screen-${theme}.png`, {
      mask: [
        view.getByTestId("inbox-row-wait"),
        view.getByTestId("inbox-row-date"),
        view.locator('input[type="datetime-local"]'),
        page.getByRole("button", { name: /^Breakpoint/ }),
      ],
    });
  });
}
