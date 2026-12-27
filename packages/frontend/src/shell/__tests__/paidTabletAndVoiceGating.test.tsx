// @vitest-environment jsdom
/// <reference types="vite/client" />
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  hasCapabilityFeature,
  resetCapabilityFeatures,
  setCapabilityFeatures,
} from "../capabilities";
import { createAtlasHost } from "../atlasHost";
import type { McpClient } from "@/mcp/McpClient";
import { WorkspaceView } from "@/views/workspace/WorkspaceView";
import type { Snapshot } from "../../../../../plugins/atlas/src/contracts";
import { preparedContext } from "../../../../../plugins/atlas/src/graph/prepared-context";
import { initialNavigation } from "../../../../../plugins/atlas/src/navigation/state";
import type { KnowledgeSource } from "../../../../../plugins/atlas/src/sources/knowledge-source";
import { KnowledgeSourceContext } from "../../../../../plugins/atlas/src/sources/source-context";
import { VoicePanel, type VoiceActions } from "../../../../../plugins/atlas/src/ui/VoicePanel";

const { callToolJson, mcp } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mcp: { callToolJson } };
});

vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("../../../../../plugins/atlas/src/voice/providers", () => ({
  recordPcm: vi.fn(),
  localOutput: { stop: vi.fn(), speak: vi.fn() },
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const SNAPSHOT = {
  sourcePath: "/demo",
  revision: "rev-1",
  aspects: [{ id: "user_scenarios", label: "Scenarios", count: 1 }],
  elements: [
    {
      id: "DSC-001",
      title: "Checkout",
      aspect: "user_scenarios",
      elementType: "detailed_scenario",
      status: "reviewed",
    },
  ],
  relationships: [],
} as unknown as Snapshot;

let container: HTMLDivElement;
let root: Root | undefined;

beforeEach(() => {
  callToolJson.mockReset();
  resetCapabilityFeatures();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(async () => {
  if (root) await act(async () => root!.unmount());
  container.remove();
  resetCapabilityFeatures();
  delete (window as unknown as Record<string, unknown>).__SPEC_EDITOR_PROJECT_KEY__;
  delete (window as unknown as Record<string, unknown>).SpeechRecognition;
  vi.restoreAllMocks();
});

describe("Paid-only Tablet UI and Voice Input gating", () => {
  it("sets DOM dataset flags from /capabilities features and gates WorkspaceView in OSS mode", async () => {
    setCapabilityFeatures(["atlas"]);
    expect(hasCapabilityFeature("tablet-ui")).toBe(false);
    expect(hasCapabilityFeature("voice-input")).toBe(false);
    expect(document.documentElement.dataset.tabletUi).toBe("disabled");
    expect(document.documentElement.dataset.voiceInput).toBe("disabled");

    await act(async () => {
      root!.render(<WorkspaceView selectedId={null} onSelect={() => {}} setViewMode={() => {}} window="24h" />);
    });
    expect(container.querySelector('[data-testid="workspace-paid-gate"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="workspace-panels"]')).toBeNull();

    setCapabilityFeatures(["atlas", "tablet-ui", "voice-input"]);
    expect(document.documentElement.dataset.tabletUi).toBe("enabled");
    expect(document.documentElement.dataset.voiceInput).toBe("enabled");

    callToolJson.mockResolvedValue({ elements: [] });
    await act(async () => {
      root!.render(<WorkspaceView selectedId={null} onSelect={() => {}} setViewMode={() => {}} window="24h" />);
    });
    expect(container.querySelector('[data-testid="workspace-paid-gate"]')).toBeNull();
    expect(container.querySelector('[data-testid="workspace-panels"]')).not.toBeNull();
  });

  it("sends X-Project-Key on atlasHost fetches and gates speech.status/transcribe in OSS mode", async () => {
    (window as unknown as Record<string, unknown>).__SPEC_EDITOR_PROJECT_KEY__ = "se";
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ engine: "host-local", ready: true, model: "ggml-base", maxSeconds: 30 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    const host = createAtlasHost({} as McpClient);
    const speech = host.speech as {
      status: () => Promise<{ ready: boolean; paidRequired?: boolean }>;
      transcribe: (b: Blob, l: string, s: AbortSignal) => Promise<unknown>;
    };

    setCapabilityFeatures(["atlas"]);
    const ossStatus = await speech.status();
    expect(ossStatus.ready).toBe(false);
    expect(ossStatus.paidRequired).toBe(true);
    expect(fetchSpy).not.toHaveBeenCalled();
    await expect(speech.transcribe(new Blob(["x"]), "en", new AbortController().signal)).rejects.toThrow(/paid/i);

    setCapabilityFeatures(["atlas", "voice-input"]);
    const paidStatus = await speech.status();
    expect(paidStatus.ready).toBe(true);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    const [, init] = fetchSpy.mock.calls[0];
    expect((init?.headers as Record<string, string>)["X-Project-Key"]).toBe("se");
  });

  it("hides VoicePanel microphone when paidRequired and executes spoken command via browser SpeechRecognition fallback in paid mode", async () => {
    const actions: VoiceActions = {
      back: vi.fn(),
      close: vi.fn(),
      scope: vi.fn(),
      reveal: vi.fn(),
      aspect: vi.fn(),
      representation: vi.fn(),
      lens: vi.fn(),
      investigate: vi.fn(),
      links: vi.fn(),
      prepare: vi.fn(),
    };
    const frame = initialNavigation.current;

    // 1. OSS mode (paidRequired: true) -> mic button is hidden
    const ossSource = {
      speech: {
        status: vi.fn().mockResolvedValue({
          engine: "host-off",
          ready: false,
          model: null,
          maxSeconds: 0,
          paidRequired: true,
        }),
        transcribe: vi.fn(),
      },
    } as unknown as KnowledgeSource;

    await act(async () => {
      root!.render(
        <KnowledgeSourceContext.Provider value={ossSource}>
          <VoicePanel
            snapshot={SNAPSHOT}
            frame={frame}
            context={preparedContext(SNAPSHOT, frame)}
            actions={actions}
            disabled={false}
            input=""
            onInput={vi.fn()}
          />
        </KnowledgeSourceContext.Provider>,
      );
    });
    expect(container.querySelector('[data-testid="push-to-talk"]')).toBeNull();

    // 2. Paid mode with host Whisper offline + browser SpeechRecognition available -> mic enabled & executes "open DSC-001"
    class FakeSpeechRecognition {
      lang = "en";
      interimResults = true;
      maxAlternatives = 1;
      continuous = true;
      onresult: ((event: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null = null;
      onerror: ((event: { error: string }) => void) | null = null;
      onend: (() => void) | null = null;
      start() {
        this.onresult?.({ results: [[{ transcript: "open DSC-001" }]] });
      }
      stop() {
        this.onend?.();
      }
      abort() {
        this.onerror?.({ error: "aborted" });
      }
    }
    (window as unknown as Record<string, unknown>).SpeechRecognition = FakeSpeechRecognition;

    const paidSource = {
      speech: {
        status: vi.fn().mockResolvedValue({
          engine: "host-off",
          ready: false,
          model: null,
          maxSeconds: 60,
        }),
        transcribe: vi.fn(),
      },
    } as unknown as KnowledgeSource;
    const onInput = vi.fn();

    await act(async () => {
      root!.render(
        <KnowledgeSourceContext.Provider value={paidSource}>
          <VoicePanel
            key="paid"
            snapshot={SNAPSHOT}
            frame={frame}
            context={preparedContext(SNAPSHOT, frame)}
            actions={actions}
            disabled={false}
            input=""
            onInput={onInput}
          />
        </KnowledgeSourceContext.Provider>,
      );
    });

    const mic = container.querySelector<HTMLButtonElement>('[data-testid="push-to-talk"]')!;
    expect(mic).not.toBeNull();
    expect(mic.disabled).toBe(false);
    mic.setPointerCapture = vi.fn();
    mic.hasPointerCapture = vi.fn().mockReturnValue(false);

    await act(async () => {
      mic.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, button: 0 }));
    });
    await act(async () => {
      mic.dispatchEvent(new MouseEvent("pointerup", { bubbles: true, button: 0 }));
    });

    expect(onInput).toHaveBeenCalledWith("open DSC-001");
    expect(actions.reveal).toHaveBeenCalledWith("DSC-001");
  });
});
