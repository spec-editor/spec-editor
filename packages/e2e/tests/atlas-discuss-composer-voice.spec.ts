import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, readPorts } from "./helpers.js";

// Exercise the real PCM recorder with Chromium's synthetic microphone. Only
// recognition is scripted; the discussion goes through the fixture server.
// The headless shell rejects getUserMedia with NotSupportedError; full Chromium does not.
test.use({ channel: "chromium", launchOptions: { args: ["--use-fake-device-for-media-stream"] } });

/** @implements CON-135 @implements CON-136 */
test("composer microphone transcribes into the shared journal thread @atlas-discuss @atlas-discuss-voice", async ({ page, context }) => {
  test.setTimeout(120_000);
  await context.grantPermissions(["microphone"]);
  const created = JSON.parse(await mcpCallTool(readPorts().mcpPort, "spec_editor_system", {
    command: "chat_new_thread", element_id: "MOD-1",
  }));
  expect(created.status).toBe("ok");
  await page.addInitScript(() => {
    const probe = { samples: 0 };
    Object.assign(window, { __discussAudio: probe });
    const NativeAudioWorkletNode = window.AudioWorkletNode;
    window.AudioWorkletNode = class extends NativeAudioWorkletNode {
      constructor(audio: BaseAudioContext, name: string, options?: AudioWorkletNodeOptions) {
        super(audio, name, options);
        this.port.addEventListener("message", (event: MessageEvent<Float32Array>) => {
          probe.samples += event.data.length;
        });
        this.port.start();
      }
    };
  });
  await page.route("**/api/atlas/speech/status", route => route.fulfill({
    json: { engine: "Fixture recognizer", ready: true, model: "fixture", maxSeconds: 30 },
  }));
  const question = "Which code implements this requirement? " + "Explain the dependencies. ".repeat(80);
  let releaseTranscript!: () => void;
  const transcriptReady = new Promise<void>(resolve => { releaseTranscript = resolve; });
  let audioBytes = 0;
  await page.route("**/api/atlas/speech?*", async route => {
    const audio = route.request().postDataBuffer()!;
    expect(audio.subarray(0, 4).toString()).toBe("RIFF");
    audioBytes = audio.length;
    await transcriptReady;
    await route.fulfill({ json: { text: question } });
  });
  try {
    await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "image", view: "atlas" });
    const inspector = page.getByRole("complementary", { name: "Selection inspector" });
    await expect(inspector).toContainText("MOD-1");
    await inspector.getByRole("tab", { name: /^Discuss/ }).click();
    const chat = page.getByTestId("atlas-discuss");
    const mic = chat.getByRole("button", { name: "Hold to dictate a follow-up" });
    await expect(mic).toBeEnabled();
    await mic.dispatchEvent("keydown", { key: " " });
    await expect(chat).toContainText("Listening…");
    await expect.poll(() => page.evaluate(() => (window as unknown as {
      __discussAudio: { samples: number };
    }).__discussAudio.samples)).toBeGreaterThan(4800);
    await mic.dispatchEvent("keyup", { key: " " });
    await expect(chat).toContainText("Transcribing…");
    await expect.poll(() => audioBytes).toBeGreaterThan(44);
    await expect(chat.getByTestId("element-chat-user")).toHaveCount(0);
    releaseTranscript();
    await expect(chat.getByTestId("element-chat-user")).toHaveText(question);
    await expect(chat.getByTestId("element-chat-input")).toHaveValue(question);
    await expect(chat.getByTestId("element-chat-assistant")).toContainText("echo: Element MOD-1:");
    await chat.getByTestId("element-chat-stop").click();
    await expect(chat.getByTestId("element-chat-stop")).toHaveCount(0);
    await expect(chat).toContainText("Stopped");

    const top = page.locator("[data-atlas-omnibox]");
    await top.fill("?What tests cover this requirement?");
    await top.press("Enter");
    await expect(chat.getByTestId("element-chat-assistant")).toHaveCount(2);
    await expect(chat.getByTestId("element-chat-stop")).toHaveCount(0);
    const saved = JSON.parse(await mcpCallTool(readPorts().mcpPort, "spec_editor_system", {
      command: "chat_thread", element_id: "MOD-1",
    }));
    expect(saved.thread).toBe(created.thread);
    expect(saved.turns).toMatchObject([
      { question, status: "stopped" },
      { question: "What tests cover this requirement?", status: "ok" },
    ]);
  } finally {
    releaseTranscript();
  }
});
