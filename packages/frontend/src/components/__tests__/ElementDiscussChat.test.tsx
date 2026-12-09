// @vitest-environment jsdom
/** @implements CON-136 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { ElementDiscussChat } from "../ElementDiscussChat";
import { elementDiscussStore, type DiscussClient, type DiscussTurn } from "@/shell/elementDiscussStore";

let root: Root, container: HTMLDivElement;
const agents = [{ key: "registry-analyst", role: "agent-1", name: "Analyst" }];
const saved: DiscussTurn = { turn_id: "stored-turn", question: "Explain it", reply: "See MOD-1 and REQ-1.", agent: "registry-analyst", status: "ok" };
function backend(owner = true, turns: DiscussTurn[] = []) {
  const journal = { turns, thread: "REQ-1", progress: "", finish: null as null | ((result: unknown) => void) };
  const call = vi.fn(async (tool: string, args: Record<string, unknown>): Promise<unknown> => {
    if (tool === "get_project_info") return { project_key: "test-project", project_path: "/fixture" };
    if (tool === "allocate_id") return { status: "ok", id: "SRC-10" };
    if (tool === "write_element") return { status: "ok" };
    switch (args.command) {
      case "chat_open": return { agents, is_owner: owner, ladder_size: 0,
        threads: Object.fromEntries((args.element_ids as string[]).map(id => [id, { turns: [...journal.turns], thread: journal.thread }])) };
      case "chat_thread": return { turns: [...journal.turns], thread: journal.thread };
      case "chat_new_thread": journal.turns = []; journal.thread = "new-thread"; return { status: "ok", thread: journal.thread };
      case "chat_progress": return { status: "running", reply: journal.progress };
      case "chat_feedback": return { status: "ok" };
      case "chat_ask_owner": return { status: "ok", question_id: "Q-10" };
      case "chat_stop": journal.finish?.({ status: "stopped", reply: journal.progress }); return { status: "ok", stopped: true };
      case "chat": return new Promise(resolve => {
        journal.finish = result => {
          journal.turns.push({ turn_id: String(args.turn_id), question: String(args.message), reply: journal.progress,
            status: (result as { status: string }).status, agent: String(args.agent) });
          resolve(result);
        };
      });
      default: throw new Error(`Unexpected tool ${tool}/${args.command}`);
    }
  });
  return { journal, call, client: { callToolJson: call } as DiscussClient };
}
async function mount(client: DiscussClient, presentation?: Parameters<typeof ElementDiscussChat>[0]["presentation"]) {
  await act(async () => root.render(<ElementDiscussChat elementId="REQ-1" mcp={client} presentation={presentation}/>));
}
function button(label: string) {
  const found = [...container.querySelectorAll<HTMLButtonElement>("button")].find(b => b.getAttribute("aria-label") === label || b.textContent === label);
  if (!found) throw new Error(`Missing button ${label}`);
  return found;
}
async function click(label: string) { await act(async () => button(label).click()); }
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true); vi.useFakeTimers();
  container = document.createElement("div"); document.body.append(container); root = createRoot(container);
});
afterEach(() => { act(() => root.unmount()); container.remove(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

test("loads registry agents, streams and stops while retaining the partial answer", async () => {
  const service = backend(); await mount(service.client);
  expect(container.querySelector<HTMLSelectElement>("select")!.value).toBe("registry-analyst");
  await click("Is it covered by tests?");
  expect(container.querySelector('[data-testid="element-chat-user"]')!.textContent).toBe("Is it covered by tests?");
  service.journal.progress = "The first words";
  await act(async () => vi.advanceTimersByTimeAsync(120));
  expect(container.querySelector('[data-testid="element-chat-assistant"]')!.textContent).toBe("The first words");
  await click("Stop");
  expect(container.textContent).toContain("Stopped");
  expect(service.call.mock.calls.find(([, args]) => args.command === "chat")![1]).toMatchObject({ agent: "registry-analyst", element_id: "REQ-1" });
  expect(service.journal.turns[0].reply).toBe("The first words");
});

test("Stop displays the final partial text even before the next progress poll", async () => {
  const service = backend(); await mount(service.client);
  await click("Is it covered by tests?");
  service.journal.progress = "The words emitted just before Stop";
  expect(container.querySelector('[data-testid="element-chat-assistant"]')).toBeNull();
  await click("Stop");
  expect(container.querySelector('[data-testid="element-chat-assistant"]')?.textContent).toBe(service.journal.progress);
  expect(container.textContent).toContain("Stopped");
});

test("a second entry point cannot silently drop a question while an answer streams", async () => {
  const service = backend(); await mount(service.client);
  await click("Is it covered by tests?");
  await expect(elementDiscussStore(service.client, "REQ-1").send("Another question")).rejects.toThrow("stop it before asking again");
  expect(service.call.mock.calls.filter(([, args]) => args.command === "chat")).toHaveLength(1);
  await click("Stop");
});

test("reopening waits for journal history before sending a follow-up", async () => {
  const service = backend(true, [saved]);
  await mount(service.client);
  await act(async () => root.render(null));
  const originalCall = service.call.getMockImplementation()!;
  let releaseHistory!: () => void;
  const historyReady = new Promise<void>(resolve => { releaseHistory = resolve; });
  service.call.mockImplementation(async (tool, args) => {
    if (args.command === "chat_open") await historyReady;
    return originalCall(tool, args);
  });
  await mount(service.client);
  let sending!: Promise<void>;
  try {
    await act(async () => { sending = elementDiscussStore(service.client, "REQ-1").send("A follow-up after reopening"); });
    expect(service.call.mock.calls.filter(([, args]) => args.command === "chat")).toHaveLength(0);
  } finally {
    await act(async () => { releaseHistory(); await historyReady; });
    await act(async () => { service.journal.finish?.({ status: "ok", reply: "The new answer" }); await sending; });
  }
  expect(container.querySelectorAll('[data-testid="element-chat-user"]')).toHaveLength(2);
  expect(container.querySelectorAll('[data-testid="element-chat-assistant"]')[1]?.textContent).toBe("The new answer");
});

test("references, Copy, feedback and source preview respond to explicit user actions", async () => {
  const service = backend(true, [saved]); const onReference = vi.fn(), onHighlight = vi.fn();
  const clipboard = { writeText: vi.fn().mockResolvedValue(undefined) };
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: clipboard });
  await mount(service.client, { onReference, onHighlight });
  expect(container.textContent).toContain("Analyst · AI"); expect(container.textContent).not.toContain("Ask owner");
  await act(async () => button("MOD-1").dispatchEvent(new MouseEvent("mouseover", { bubbles: true })));
  expect(onHighlight).toHaveBeenCalledWith("MOD-1");
  await click("MOD-1"); expect(onReference).toHaveBeenLastCalledWith("MOD-1", false);
  await act(async () => button("MOD-1").dispatchEvent(new MouseEvent("click", { bubbles: true, metaKey: true })));
  expect(onReference).toHaveBeenLastCalledWith("MOD-1", true);
  await click("Copy"); expect(clipboard.writeText).toHaveBeenCalledWith(saved.reply);
  await click("Thumbs up"); expect(button("Thumbs up").getAttribute("aria-pressed")).toBe("true");
  await click("Make a source");
  expect(container.querySelector('[role="dialog"]')?.getAttribute("aria-label")).toBe("Source preview");
  expect(service.call.mock.calls.some(([tool]) => tool === "allocate_id" || tool === "write_element")).toBe(false);
  await click("Create source");
  expect(service.call.mock.calls.find(([tool]) => tool === "allocate_id")![1]).toMatchObject({ prefix: "SRC", project_key: "test-project" });
  expect(service.call.mock.calls.find(([tool]) => tool === "write_element")![1]).toMatchObject({ intent: "create", id: "SRC-10", status: "draft", content: expect.stringContaining(saved.reply) });
  expect(container.textContent).toContain("Source SRC-10 created");
});

test("new thread persists and Shift+Enter keeps a multiline draft", async () => {
  const service = backend(true, [saved]); await mount(service.client);
  await click("New thread"); expect(container.querySelectorAll('[data-testid="element-chat-user"]')).toHaveLength(0);
  expect(service.journal.thread).toBe("new-thread");
  const textarea = container.querySelector<HTMLTextAreaElement>("textarea")!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(textarea, "Two\nlines");
    textarea.dispatchEvent(new Event("input", { bubbles: true }));
  });
  const newline = new KeyboardEvent("keydown", { key: "Enter", shiftKey: true, bubbles: true, cancelable: true });
  await act(async () => textarea.dispatchEvent(newline));
  expect(newline.defaultPrevented).toBe(false);
  expect(service.call.mock.calls.some(([, args]) => args.command === "chat")).toBe(false);
  await act(async () => textarea.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true })));
  expect(container.querySelector('[data-testid="element-chat-user"]')?.textContent).toBe("Two\nlines");
  await click("Stop");
});

test("a non-owner reviews an Inbox question with element and thread context", async () => {
  const service = backend(false, [saved]); await mount(service.client);
  await click("Ask owner");
  expect(service.call.mock.calls.some(([, args]) => args.command === "chat_ask_owner")).toBe(false);
  await click("Send to owner");
  expect(service.call.mock.calls.find(([, args]) => args.command === "chat_ask_owner")![1]).toMatchObject({ element_id: "REQ-1", thread: "REQ-1", summary: expect.stringContaining(saved.reply), options: expect.any(Array) });
  expect(container.textContent).toContain("Question Q-10 sent to the owner");
});

test("streaming respects a reader who scrolled up", async () => {
  const service = backend(true, [saved]); await mount(service.client);
  const transcript = container.querySelector<HTMLUListElement>("ul")!;
  Object.defineProperties(transcript, { scrollHeight: { value: 1000 }, clientHeight: { value: 200 } });
  transcript.scrollTop = 100;
  await act(async () => transcript.dispatchEvent(new Event("scroll", { bubbles: true })));
  let sending: Promise<void>;
  await act(async () => { sending = elementDiscussStore(service.client, "REQ-1").send("Next question"); });
  service.journal.progress = "A new streamed answer";
  await act(async () => vi.advanceTimersByTimeAsync(120)); expect(transcript.scrollTop).toBe(100);
  await act(async () => { service.journal.finish?.({ status: "ok", reply: service.journal.progress }); await sending; });
  expect(transcript.scrollTop).toBe(100);
});

function allowMicrophone() {
  vi.stubGlobal("navigator", Object.create(navigator, { permissions: { value: {
    query: vi.fn().mockResolvedValue({ state: "granted", onchange: null }),
  } } }));
}

test.each([" ", "Enter"])("a short %j microphone hold sends once after recording initializes", async key => {
  allowMicrophone();
  const service = backend();
  const audio = new Blob(["recorded audio"], { type: "audio/wav" });
  const recording = { finish: vi.fn().mockResolvedValue(audio), cancel: vi.fn() };
  let ready!: (value: typeof recording) => void;
  const voice = {
    status: vi.fn().mockResolvedValue({ ready: true }),
    record: vi.fn(() => new Promise<typeof recording>(resolve => { ready = resolve; })),
    transcribe: vi.fn().mockResolvedValue("Explain the tests for this requirement"),
  };
  await mount(service.client, { voice, context: { lens: "tests" } });
  const mic = button("Hold to dictate a follow-up");
  await act(async () => mic.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true })));
  expect(container.textContent).toContain("Listening…");
  await act(async () => mic.dispatchEvent(new KeyboardEvent("keyup", { key, bubbles: true, cancelable: true })));
  await act(async () => { ready(recording); });
  expect(voice.transcribe).toHaveBeenCalledWith(audio, expect.any(AbortSignal));
  expect(recording.cancel).not.toHaveBeenCalled();
  const calls = service.call.mock.calls.filter(([, args]) => args.command === "chat");
  expect(calls).toHaveLength(1);
  expect(calls[0][1]).toMatchObject({ element_id: "REQ-1", message: "Explain the tests for this requirement", context: { lens: "tests" } });
  expect(container.querySelector<HTMLTextAreaElement>("textarea")!.value).toBe("Explain the tests for this requirement");
  await click("Stop");
  expect(container.textContent).toContain("Stopped");
});

test("Stop during audio finalization prevents transcription and sending", async () => {
  allowMicrophone();
  const service = backend();
  let finish!: (value: Blob) => void;
  const recording = { finish: vi.fn(() => new Promise<Blob>(resolve => { finish = resolve; })), cancel: vi.fn() };
  const voice = { status: vi.fn().mockResolvedValue({ ready: true }), record: vi.fn().mockResolvedValue(recording), transcribe: vi.fn().mockResolvedValue("Do not send this") };
  await mount(service.client, { voice });
  const mic = button("Hold to dictate a follow-up");
  await act(async () => mic.dispatchEvent(new KeyboardEvent("keydown", { key: " ", bubbles: true, cancelable: true })));
  await act(async () => mic.dispatchEvent(new KeyboardEvent("keyup", { key: " ", bubbles: true, cancelable: true })));
  expect(container.textContent).toContain("Transcribing…");
  await click("Stop");
  await act(async () => { finish(new Blob(["audio"])); });
  expect(recording.cancel).toHaveBeenCalledOnce();
  expect(voice.transcribe).not.toHaveBeenCalled();
  expect(service.call.mock.calls.filter(([, args]) => args.command === "chat")).toHaveLength(0);
});
