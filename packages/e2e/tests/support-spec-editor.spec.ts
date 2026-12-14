import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, type TestInfo } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

// @implements WID-163
// @implements WID-163.render_support_control
/**
 * WID-163 — «Support spec-editor» header control in the free-version WID-027
 * slot (yielding to «Update available» WID-162 when a newer release exists),
 * limits form, installation activity metrics and bonus progress indicator.
 */

interface UpdateReply {
  state: string;
  installed: string;
  newer: string | null;
  notes_url: string | null;
  running_work: string[];
  message: string;
  output: string;
  commands: string[];
}

interface SupportReply {
  enabled: boolean;
  limits: {
    cpuSharePercent: number;
    diskSpaceGb: number;
    windowSharePercent: number;
    allowedHours: string;
    account: string;
  };
  activity: {
    runs: number;
    tokens: number;
    windowShareUsedPercent: number;
  };
  bonus: {
    progressPercent: number;
    targetWindowSharePercent: number;
    freeMonthsEarned: number;
  };
}

const NOTHING_NEWER: UpdateReply = {
  state: "idle",
  installed: "2.0",
  newer: null,
  notes_url: null,
  running_work: [],
  message: "",
  output: "",
  commands: [],
};

const NEWER_RELEASE: UpdateReply = {
  ...NOTHING_NEWER,
  newer: "2.0.1",
  notes_url: "https://github.com/spec-editor/spec-editor/releases/tag/v2.0.1",
};

async function installFreeVersionServer(page: Page) {
  const state: {
    update: UpdateReply;
    support: SupportReply;
    saves: Array<{ enabled: boolean; limits: SupportReply["limits"] }>;
  } = {
    update: NOTHING_NEWER,
    support: {
      enabled: false,
      limits: {
        cpuSharePercent: 25,
        diskSpaceGb: 10,
        windowSharePercent: 10,
        allowedHours: "22:00-07:00",
        account: "",
      },
      activity: {
        runs: 4,
        tokens: 148000,
        windowShareUsedPercent: 12,
      },
      bonus: {
        progressPercent: 60,
        targetWindowSharePercent: 20,
        freeMonthsEarned: 1,
      },
    },
    saves: [],
  };

  const consoleErrors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      consoleErrors.push(`${msg.text()} (${msg.location().url})`);
    }
  });

  await page.exposeFunction("__fakeSupportBackend", (route: string, method: string, body: string | null) => {
    if (route === "/api/update") {
      return { status: 200, answer: state.update };
    }
    if (method === "POST" && body) {
      const parsed = JSON.parse(body) as { enabled: boolean; limits: SupportReply["limits"] };
      state.saves.push(parsed);
      state.support = {
        ...state.support,
        enabled: parsed.enabled,
        limits: parsed.limits,
      };
    }
    return { status: 200, answer: state.support };
  });

  await page.addInitScript(() => {
    const win = window as unknown as Record<string, any>;
    win.__SPEC_EDITOR_PLUGIN_MANIFESTS__ = [];
    win.__SPEC_EDITOR_UPDATE_SESSION__ = "e2e-support-session";
    win.__SPEC_EDITOR_SUPPORT_API__ = "/api/support";
    const realFetch = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      if (input === "/api/update" || input === "/api/support") {
        const reply = await win.__fakeSupportBackend(
          String(input),
          init?.method ?? "GET",
          typeof init?.body === "string" ? init.body : null,
        );
        return new Response(JSON.stringify(reply.answer), {
          status: reply.status,
          headers: { "Content-Type": "application/json" },
        });
      }
      return realFetch(input, init);
    };
  });

  const verifyClean = async () => {
    await expect(page.locator(".error-state")).toHaveCount(0);
    await expect(
      page.locator('[role="alert"]:visible, [data-testid$="-toast"]:visible').filter({ hasText: /\S/ }),
    ).toHaveCount(0);
    expect(consoleErrors, "unexpected console errors").toEqual([]);
  };

  return { state, verifyClean };
}

async function settleForScreenshot(page: Page) {
  await page.mouse.move(0, page.viewportSize()!.height - 1);
  await page.evaluate(() => {
    (document.activeElement as HTMLElement | null)?.blur();
    document.dispatchEvent(new CustomEvent("spec-editor:tooltip-hide"));
  });
  await expect(page.getByRole("tooltip")).toBeHidden();
}

async function attachPageShot(page: Page, testInfo: TestInfo, name: string) {
  const file = testInfo.outputPath(`${name}.png`);
  await page.screenshot({ path: file });
  await testInfo.attach(name, { path: file, contentType: "image/png" });
}

test("WID-163 Support spec-editor header control, limits save, activity and bonus progress @support-spec-editor", async ({
  page,
}, testInfo) => {
  const { state, verifyClean } = await installFreeVersionServer(page);
  const header = page.locator('[data-spec-id="WID-056"]');
  const supportWidget = header.locator('[data-spec-id="WID-163"]');
  const supportButton = header.getByTestId("support-spec-editor-button");
  const bonusProgress = header.getByTestId("support-bonus-progress");
  const updateButton = header.getByTestId("update-available-button");

  const headerButtonIds = () =>
    header.locator("button").evaluateAll((buttons) => buttons.map((b) => b.getAttribute("data-testid")));

  // 1. Free version opens with Support spec-editor off by default in the WID-027 slot (before theme-switch).
  await openView(page, "diagram");
  await expect(supportWidget).toBeVisible();
  await expect(supportButton).toBeVisible();
  await expect(supportButton).toContainText("Support spec-editor");
  await expect(header.getByTestId("support-control-state")).toHaveText("Off");
  await expect(header.getByTestId("report-bug-button")).toHaveCount(0);
  await expect(updateButton).toHaveCount(0);
  await expect(bonusProgress).toHaveAttribute("aria-valuenow", "60");
  await expect(header.getByTestId("support-bonus-percent")).toHaveText("60%");

  const initialButtons = await headerButtonIds();
  const supportSlot = initialButtons.indexOf("support-spec-editor-button");
  expect(supportSlot).toBeGreaterThanOrEqual(0);
  expect(initialButtons[supportSlot + 1]).toBe("theme-switch");

  await settleForScreenshot(page);
  await attachPageShot(page, testInfo, "1-header-support-off");
  await expect(supportWidget).toHaveScreenshot("support-control-off.png");

  // 2. Yielding to WID-162 «Update available» in that exact slot when a newer release is known.
  state.update = NEWER_RELEASE;
  await page.reload();
  await expect(updateButton).toBeVisible();
  await expect(updateButton).toHaveText("Update available");
  await expect(supportButton).toHaveCount(0);
  const updateButtons = await headerButtonIds();
  expect(updateButtons).toEqual(
    initialButtons.map((id) => (id === "support-spec-editor-button" ? "update-available-button" : id)),
  );
  await attachPageShot(page, testInfo, "2-header-yields-to-update");

  // Restore no-newer state so Support spec-editor holds the slot again.
  state.update = NOTHING_NEWER;
  await page.reload();
  await expect(supportButton).toBeVisible();
  await expect(header.getByTestId("support-control-state")).toHaveText("Off");

  // 3. Open panel, toggle on, enter and save CPU, disk, usage window, hours and account limits.
  await supportButton.click();
  const dialog = page.getByRole("dialog", { name: "Support spec-editor" });
  await expect(dialog).toBeVisible();

  const axe = await new AxeBuilder({ page }).include('[role="dialog"][aria-modal="true"]').analyze();
  expect(axe.violations, JSON.stringify(axe.violations)).toEqual([]);

  await dialog.getByTestId("support-mode-toggle").check();
  await dialog.getByTestId("support-limit-cpu").fill("40");
  await dialog.getByTestId("support-limit-disk").fill("25");
  await dialog.getByTestId("support-limit-window").fill("15");
  await dialog.getByTestId("support-limit-hours").fill("23:00-06:00");
  await dialog.getByTestId("support-limit-account").fill("claude-main");
  await dialog.getByTestId("support-save").click();

  expect(state.saves).toEqual([
    {
      enabled: true,
      limits: {
        cpuSharePercent: 40,
        diskSpaceGb: 25,
        windowSharePercent: 15,
        allowedHours: "23:00-06:00",
        account: "claude-main",
      },
    },
  ]);

  await expect(dialog.getByTestId("support-saved-notice")).toHaveText("Limits saved.");
  await expect(dialog.getByTestId("support-saved-limits")).toContainText(
    "On · CPU 40% · Disk 25 GB · Window 15% · Hours 23:00-06:00 · Account claude-main",
  );
  await expect(dialog.getByTestId("support-activity-runs")).toHaveText("4");
  await expect(dialog.getByTestId("support-activity-tokens")).toHaveText("148,000");
  await expect(dialog.getByTestId("support-activity-window")).toHaveText("12%");
  await expect(dialog.getByTestId("support-dialog-bonus-bar")).toHaveAttribute("aria-valuenow", "60");
  await expect(dialog.getByTestId("support-dialog-bonus-text")).toContainText(
    "60% toward the next free month of the paid plugin",
  );
  await expect(dialog.getByTestId("support-dialog-bonus-months")).toHaveText("Free months earned: 1");

  await settleForScreenshot(page);
  await attachPageShot(page, testInfo, "3-support-dialog-saved");
  await expect(dialog).toHaveScreenshot("support-dialog-saved.png");

  // 4. Close dialog and verify header control reflects the saved On state and persists across reload.
  await dialog.getByTestId("support-close").click();
  await expect(dialog).toHaveCount(0);
  await expect(header.getByTestId("support-control-state")).toHaveText("On");
  await expect(bonusProgress).toHaveAttribute("aria-valuenow", "60");

  await settleForScreenshot(page);
  await attachPageShot(page, testInfo, "4-header-support-on");
  await expect(supportWidget).toHaveScreenshot("support-control-on.png");

  await page.reload();
  await expect(header.getByTestId("support-control-state")).toHaveText("On");
  await verifyClean();
});
