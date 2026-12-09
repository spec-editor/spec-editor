import { expect } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/** @implements REQ-182 — include the isolated component unit test in the acceptance command. */
test("VoicePanel mocked-provider unit test @atlas-voice-unavailable", () => {
  const output = execFileSync(process.execPath, [
    "node_modules/vitest/vitest.mjs", "run", "src/shell/__tests__/atlasVoiceUnavailable.test.tsx",
    "--testNamePattern", "@atlas-voice-unavailable",
  ], {
    cwd: fileURLToPath(new URL("../../frontend/", import.meta.url)),
    encoding: "utf8",
    timeout: 50_000,
  });
  expect(output).toMatch(/2 passed/);
});

/**
 * Without a voice service the microphone button is disabled with a tooltip,
 * and a click sends no request and logs no console error.
 *
 * @implements REQ-182
 */
test("voice button disabled without a voice service @atlas-voice-unavailable", async ({ page, context }) => {
  test.setTimeout(120_000);
  await context.grantPermissions(["microphone"]);
  const requests: string[] = [];
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];
  page.on("console", (message) => { if (message.type() === "error") consoleErrors.push(message.text()); });
  page.on("pageerror", (error) => pageErrors.push(error.message));
  page.on("request", (r) => { if (/speech|transcrib|voice/i.test(r.url()) && r.method() !== "GET") requests.push(r.url()); });
  await page.route("**/api/atlas/speech/status", (route) => route.fulfill({
    json: { engine: "Unavailable test provider", ready: false, model: null, maxSeconds: 30 },
  }));
  await page.addInitScript(() => {
    const probe = { recordingRequests: 0 };
    Object.assign(window, { __voiceUnavailableProbe: probe });
    Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: {
      getUserMedia: () => {
        probe.recordingRequests++;
        return Promise.reject(new Error("Unexpected recording request"));
      },
    } });
  });
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
  const mic = page.getByTestId("push-to-talk");
  await expect(mic).toBeVisible({ timeout: 30_000 });
  await page.getByRole("button", { name: /^Conversation/ }).click();
  await expect(page.getByTestId("speech-status")).toHaveText("Unavailable test provider");
  await expect(mic).toBeDisabled();
  await expect(mic).toHaveAttribute("title", "Voice input is not available on this server");
  await mic.click({ force: true });
  await expect(page.getByTestId("voice-panel")).toHaveAttribute("data-phase", "idle");
  expect(await page.evaluate(() => (window as unknown as {
    __voiceUnavailableProbe: { recordingRequests: number };
  }).__voiceUnavailableProbe.recordingRequests)).toBe(0);
  expect(requests).toEqual([]);
  await page.screenshot({ path: test.info().outputPath("atlas-voice-unavailable.png") });
  await test.info().attach("atlas-voice-unavailable", { path: test.info().outputPath("atlas-voice-unavailable.png"), contentType: "image/png" });
  expect(consoleErrors, "console errors with the unavailable speech provider").toEqual([]);
  expect(pageErrors, "uncaught errors with the unavailable speech provider").toEqual([]);
});
