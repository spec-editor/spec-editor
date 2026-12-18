import fs from "node:fs";
import path from "node:path";
import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, readPorts, uiLabel } from "./helpers.js";

// @implements WID-169
// @implements WID-169.render_methodology_wizard
// @implements WID-169.propose_start_methodology
/**
 * WID-169 — Start-time methodology selection wizard on SCR-006.
 * Verifies opening the wizard in the UI, proposing a methodology with topic
 * reasons from both a product description and a repository path, matching
 * committed reference screenshots, and producing zero console errors.
 */

function trackConsoleErrors(page: Page): string[] {
  const consoleErrors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      consoleErrors.push(msg.text());
    }
  });
  page.on("pageerror", (err) => {
    consoleErrors.push(err.message);
  });
  return consoleErrors;
}

async function openMethodologyWizardOnScr006(page: Page): Promise<void> {
  await page.route("**/api/funnel/ui-view", (route) => route.fulfill({ status: 204 }));
  await openElementViewByUrl(page, {
    time: "design",
    media: "text",
    viewTestId: "view-diagram",
  });

  const screen = page.locator('[data-spec-id="SCR-006"]');
  await expect(screen).toBeVisible();

  const toolbar = screen.locator('[data-spec-id="WID-056"]');
  const openBtn = toolbar.getByTestId("open-methodology-wizard");
  const more = toolbar.getByRole("button", { name: "More controls" });
  if ((await more.count()) > 0 && !(await openBtn.isVisible())) {
    await more.click();
  }
  await expect(openBtn).toBeVisible();
  await expect(openBtn).toHaveText(uiLabel("navMethodologyWizard"));
  await openBtn.click();
  await expect(openBtn).toHaveAttribute("aria-pressed", "true");
  await page.setViewportSize({ width: 1440, height: 2000 });
}

test("SCR-006 methodology selection wizard proposes a methodology with topic reasons from product description and matches reference screenshot", async ({
  page,
}) => {
  const consoleErrors = trackConsoleErrors(page);
  await openMethodologyWizardOnScr006(page);

  const wizard = page.locator('[data-spec-id="WID-169"]');
  await expect(wizard).toBeVisible();
  await expect(wizard).toHaveAttribute("data-loading", "false");

  const description =
    "Software requirements system with modules, user scenarios, data schemas, and interface widgets";
  const descField = wizard.getByTestId("methodology-wizard-description");
  await descField.fill(description);
  await wizard.getByTestId("methodology-wizard-submit").click();

  const proposal = wizard.getByTestId("methodology-wizard-proposal");
  await expect(proposal).toBeVisible({ timeout: 15_000 });
  await expect(wizard).toHaveAttribute("data-loading", "false");

  await expect(proposal).toHaveAttribute("data-methodology-name", "waterfall");
  await expect(wizard.getByTestId("methodology-wizard-proposed-name")).toHaveText("waterfall");
  await expect(wizard.getByTestId("methodology-wizard-source-badge")).toHaveText(
    uiLabel("methodologyWizardSourceCatalog"),
  );
  await expect(wizard.getByTestId("methodology-wizard-domain-badge")).toHaveText("software");

  const reasons = wizard.getByTestId("methodology-wizard-reasons");
  await expect(reasons).toContainText("domain 'software' matches");
  await expect(reasons).toContainText("tags match");

  const topicCards = wizard.getByTestId("methodology-wizard-topic-card");
  await expect(topicCards).toHaveCount(8);
  await expect(topicCards.nth(0)).toHaveAttribute("data-topic-name", "sources");
  await expect(topicCards.nth(0).getByTestId("methodology-wizard-topic-title")).toHaveText(
    "Sources",
  );
  await expect(topicCards.nth(0).getByTestId("methodology-wizard-topic-reason")).toContainText(
    "Included for your product description",
  );
  await expect(topicCards.nth(1)).toHaveAttribute("data-topic-name", "modules");
  await expect(topicCards.nth(1).getByTestId("methodology-wizard-topic-reason")).toContainText(
    "Included for your product description",
  );

  await expect(
    page.locator(
      '[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]',
    ),
  ).toHaveCount(0);
  expect(consoleErrors).toEqual([]);

  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  await page.mouse.move(0, 0);
  await expect(wizard).toHaveScreenshot("methodology-wizard-description.png");

  await wizard.getByTestId("methodology-wizard-confirm").click();
  await expect(wizard.getByTestId("methodology-wizard-confirmed")).toContainText("waterfall");
  expect(consoleErrors).toEqual([]);
});

test("SCR-006 methodology selection wizard scans a repository path, shows detected signals and topic reasons, and matches reference screenshot", async ({
  page,
}) => {
  const ports = readPorts();
  const repoDir = path.join(path.dirname(ports.projectDir), "sample-repo");
  fs.rmSync(repoDir, { recursive: true, force: true });
  fs.mkdirSync(path.join(repoDir, "docs"), { recursive: true });
  fs.mkdirSync(path.join(repoDir, "src"), { recursive: true });
  fs.writeFileSync(
    path.join(repoDir, "README.md"),
    "# Sample Software System\nArchitecture with modules, user scenarios, and non-functional requirements.\n",
    "utf8",
  );
  fs.writeFileSync(
    path.join(repoDir, "package.json"),
    JSON.stringify(
      {
        name: "sample-system",
        description: "Software requirements and architecture model",
        keywords: ["software", "requirements"],
      },
      null,
      2,
    ),
    "utf8",
  );
  const beforeEntries = fs.readdirSync(repoDir).sort();

  try {
    const consoleErrors = trackConsoleErrors(page);
    await openMethodologyWizardOnScr006(page);

    const wizard = page.locator('[data-spec-id="WID-169"]');
    await expect(wizard).toBeVisible();
    await expect(wizard).toHaveAttribute("data-loading", "false");

    const repoInput = wizard.getByTestId("methodology-wizard-repository");
    await repoInput.fill("../sample-repo");
    await wizard.getByTestId("methodology-wizard-submit").click();

    const proposal = wizard.getByTestId("methodology-wizard-proposal");
    await expect(proposal).toBeVisible({ timeout: 15_000 });
    await expect(wizard).toHaveAttribute("data-loading", "false");

    await expect(proposal).toHaveAttribute("data-methodology-name", "waterfall");
    await expect(wizard.getByTestId("methodology-wizard-proposed-name")).toHaveText("waterfall");

    const signals = wizard.getByTestId("methodology-wizard-signals");
    await expect(signals).toBeVisible();
    await expect(signals).toContainText("Detected repository files: README.md, package.json");
    await expect(signals).toContainText("Top-level folders: docs, src");

    const topicCards = wizard.getByTestId("methodology-wizard-topic-card");
    await expect(topicCards).toHaveCount(8);
    await expect(topicCards.nth(0).getByTestId("methodology-wizard-topic-reason")).toContainText(
      "Included for the scanned repository",
    );

    expect(fs.readdirSync(repoDir).sort()).toEqual(beforeEntries);
    await expect(
      page.locator(
        '[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]',
      ),
    ).toHaveCount(0);
    expect(consoleErrors).toEqual([]);

    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
    await page.mouse.move(0, 0);
    await expect(wizard).toHaveScreenshot("methodology-wizard-repository.png");
  } finally {
    fs.rmSync(repoDir, { recursive: true, force: true });
  }
});
