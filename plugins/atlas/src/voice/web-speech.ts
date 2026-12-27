/** Browser Web Speech API fallback (SpeechRecognition / webkitSpeechRecognition). */

interface WebSpeechRecognitionLike {
  lang: string;
  interimResults: boolean;
  maxAlternatives: number;
  continuous: boolean;
  onresult: ((event: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
  onerror: ((event: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}

type WebSpeechCtor = new () => WebSpeechRecognitionLike;

function getWebSpeechCtor(): WebSpeechCtor | null {
  if (typeof window === "undefined") return null;
  const win = window as unknown as {
    SpeechRecognition?: WebSpeechCtor;
    webkitSpeechRecognition?: WebSpeechCtor;
  };
  return win.SpeechRecognition ?? win.webkitSpeechRecognition ?? null;
}

export function webSpeechAvailable(): boolean {
  return getWebSpeechCtor() !== null;
}

export interface WebSpeechSession {
  finish(): Promise<string>;
  cancel(): void;
}

export function startWebSpeechRecognition(
  language: string,
  signal: AbortSignal,
): WebSpeechSession {
  const Ctor = getWebSpeechCtor();
  if (!Ctor) throw new Error("Browser speech recognition is not supported here.");
  const rec = new Ctor();
  rec.lang = language || "en";
  rec.interimResults = true;
  rec.maxAlternatives = 1;
  rec.continuous = true;
  let transcript = "";
  let settled = false;
  let resolveDone: ((text: string) => void) | null = null;
  let rejectDone: ((err: Error) => void) | null = null;
  const done = new Promise<string>((resolve, reject) => {
    resolveDone = resolve;
    rejectDone = reject;
  });
  const finishResolve = () => {
    if (settled) return;
    settled = true;
    signal.removeEventListener("abort", onAbort);
    resolveDone?.(transcript.trim());
  };
  const failReject = (msg: string) => {
    if (settled) return;
    settled = true;
    signal.removeEventListener("abort", onAbort);
    rejectDone?.(new Error(msg));
  };
  const onAbort = () => {
    try {
      rec.abort();
    } catch {
      /* ignore */
    }
    failReject("Cancelled.");
  };
  signal.addEventListener("abort", onAbort, { once: true });
  rec.onresult = (event) => {
    const parts: string[] = [];
    for (let i = 0; i < event.results.length; i++) {
      const alt = event.results[i]?.[0]?.transcript;
      if (alt) parts.push(alt.trim());
    }
    transcript = parts.join(" ").trim();
  };
  rec.onerror = (event) => {
    if (event.error === "aborted") failReject("Cancelled.");
    else if (event.error === "not-allowed" || event.error === "service-not-allowed")
      failReject("Allow microphone access in your browser to talk");
    else if (event.error === "no-speech") finishResolve();
    else failReject(`Speech recognition error: ${event.error}`);
  };
  rec.onend = () => finishResolve();
  rec.start();
  return {
    cancel() {
      try {
        rec.abort();
      } catch {
        /* ignore */
      }
      failReject("Cancelled.");
    },
    async finish() {
      try {
        rec.stop();
      } catch {
        /* ignore */
      }
      const text = await done;
      if (!text)
        throw new Error("No speech detected. Hold the microphone button while speaking.");
      return text;
    },
  };
}
