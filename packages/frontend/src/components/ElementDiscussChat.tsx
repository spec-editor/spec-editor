"use client";

/** The core thread is shared by the element card and Atlas.
 * @implements CON-043
 * @implements CON-044
 * @implements CON-045
 * @implements CON-136
 * @implements CON-143 — a file:line in an answer opens a read-only view of the file
 * @implements CON-144
 */
import { Fragment, type ReactNode, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import type { McpClient } from "@/mcp/McpClient";
import { useMcp } from "@/mcp/McpContext";
import { getProjectPath } from "@/mcp/McpClient";
import { requestElementChat, useElementChatRequest } from "@/shell/elementChat";
import { agentLabel, elementDiscussStore } from "@/shell/elementDiscussStore";
import { uiText } from "@/config/uiPresentation";
import styles from "./ElementDiscussChat.module.css";

export interface DiscussPresentation {
  title?: string; status?: string; elementType?: string; pinned?: boolean; context?: unknown;
  onPin?: () => void;
  onReference?: (id: string, select: boolean) => void;
  onHighlight?: (id: string | null) => void;
  voice?: {
    status(signal: AbortSignal): Promise<{ ready: boolean }>;
    record(signal: AbortSignal, onLimit: () => void): Promise<{ finish(): Promise<Blob>; cancel(): void }>;
    transcribe(audio: Blob, signal: AbortSignal): Promise<string>;
  };
}

type VoiceCapture = { controller: AbortController; released?: boolean; finishing?: boolean; recording?: { finish(): Promise<Blob>; cancel(): void } };

function References({ text, presentation, onLocation }: { text: string; presentation?: DiscussPresentation; onLocation?: (path: string, line: number) => void }) {
  const parts = text.split(/\b([A-Z]{2,12}-(?:[A-Z]+-)*\d+(?:-[A-Za-z0-9]+)*)\b|((?:[\w.-]+\/)*[\w.-]+\.[A-Za-z]{1,6}:\d+)/g);
  const nodes: ReactNode[] = [];
  for (let i = 0; i < parts.length; i += 3) {
    nodes.push(<Fragment key={`t${i}`}>{parts[i]}</Fragment>);
    const id = parts[i + 1], loc = parts[i + 2];
    if (loc) {
      const at = loc.lastIndexOf(":");
      nodes.push(onLocation
        ? <button type="button" key={`l${i}`} className={styles.reference} data-testid="code-location"
          onClick={() => onLocation(loc.slice(0, at), Number(loc.slice(at + 1)))}>{loc}</button>
        : <Fragment key={`l${i}`}>{loc}</Fragment>);
    } else if (id) {
      nodes.push(presentation?.onReference
        ? <button type="button" key={`r${i}`} className={styles.reference} title={`Centre ${id}; Cmd/Ctrl-click to select`}
          onMouseEnter={() => presentation.onHighlight?.(id)} onMouseLeave={() => presentation.onHighlight?.(null)}
          onFocus={() => presentation.onHighlight?.(id)} onBlur={() => presentation.onHighlight?.(null)}
          onClick={event => presentation.onReference?.(id, event.metaKey || event.ctrlKey)}>{id}</button>
        : <Fragment key={`r${i}`}>{id}</Fragment>);
    }
  }
  return <>{nodes}</>;
}

export function ElementDiscussChat({ elementId, mcp, presentation }: {
  elementId: string | null; mcp: Pick<McpClient, "callToolJson">; presentation?: DiscussPresentation;
}) {
  const store = elementDiscussStore(mcp, elementId);
  const state = useSyncExternalStore(store.subscribe, store.snapshot, store.snapshot);
  const request = useElementChatRequest();
  const consumed = useRef<object | null>(null);
  const [starting, setStarting] = useState(false);
  // CON-045: an Inbox question is the first message, so the previous thread
  // stays hidden until its new thread has started.
  const opening = starting || request?.elementId === elementId;
  const turns = opening ? [] : state.turns;
  const [text, setText] = useState("");
  const [menu, setMenu] = useState(false);
  const [notice, setNotice] = useState("");
  const [source, setSource] = useState<{ title: string; content: string } | null>(null);
  const [ownerQuestion, setOwnerQuestion] = useState<{ question: string; options: string; summary: string } | null>(null);
  const [saving, setSaving] = useState(false);
  const [viewer, setViewer] = useState<{ path: string; line: number; start: number; content: string; error?: string } | null>(null);
  // CON-143: read-only view of the file at the line, highlighted.
  const openLocation = (path: string, line: number) => {
    const start = Math.max(1, line - 20);
    setViewer({ path, line, start, content: "" });
    mcp.callToolJson<{ content?: string; start_line?: number; error?: string }>("read_file", { code_dir: getProjectPath().replace(/\/$/, ""), file_path: path, start_line: start, end_line: line + 40 })
      .then(r => setViewer({ path, line, start: r.start_line ?? start, content: r.content ?? "", error: r.error }))
      .catch((e: unknown) => setViewer({ path, line, start, content: "", error: e instanceof Error ? e.message : String(e) }));
  };
  const [micAllowed, setMicAllowed] = useState(false);
  const [voiceReady, setVoiceReady] = useState(false);
  const [voicePhase, setVoicePhase] = useState("idle");
  const voiceCapture = useRef<VoiceCapture | null>(null);
  const finishVoice = useRef<() => void>(() => {});
  const composer = useRef<HTMLTextAreaElement>(null), transcript = useRef<HTMLUListElement>(null);
  const follow = useRef(true);
  useEffect(() => {
    const controller = new AbortController();
    setVoiceReady(false);
    presentation?.voice?.status(controller.signal).then(status => { if (!controller.signal.aborted) setVoiceReady(status.ready); }).catch(() => {});
    return () => controller.abort();
  }, [presentation?.voice]);
  useEffect(() => {
    if (state.isOwner || !state.ready) return;
    const timer = setInterval(() => { void store.refreshOwnerAnswers().catch(error => setNotice(String(error))); }, 2000);
    return () => clearInterval(timer);
  }, [state.isOwner, state.ready, store]);
  useEffect(() => {
    let current = true, permission: PermissionStatus | undefined;
    navigator.permissions?.query({ name: "microphone" as PermissionName }).then(value => {
      permission = value;
      const update = () => { if (current) setMicAllowed(value.state === "granted"); };
      value.onchange = update; update();
    }).catch(() => {});
    return () => { current = false; if (permission) permission.onchange = null; voiceCapture.current?.controller.abort(); voiceCapture.current?.recording?.cancel(); };
  }, []);
  useLayoutEffect(() => { if (composer.current) { composer.current.style.height = "auto"; composer.current.style.height = `${Math.min(composer.current.scrollHeight, 180)}px`; } }, [text]);
  useLayoutEffect(() => { if (follow.current && transcript.current) transcript.current.scrollTop = transcript.current.scrollHeight; }, [state.turns]);
  useEffect(() => {
    if (!request || request.elementId !== elementId || consumed.current === request) return;
    let mounted = true;
    queueMicrotask(() => {
      if (!mounted) return;
      consumed.current = request; setStarting(true); requestElementChat(null);
      void (async () => {
        try {
          await store.load();
          if (store.snapshot().busy) await store.stop();
          if (store.snapshot().turns.length) await store.newThread();
        } finally { setStarting(false); }
        await store.send(request.question, undefined, undefined, request.agent);
      })().catch(error => setNotice(String(error)));
    });
    return () => { mounted = false; };
  }, [request, elementId, store]);

  const run = async (action: () => Promise<unknown>, success?: string) => {
    setNotice("");
    try { await action(); if (success) setNotice(success); }
    catch (error) { setNotice(error instanceof Error ? error.message : String(error)); }
  };
  const send = (message = text) => {
    if (!message.trim() || state.busy || voicePhase !== "idle") return;
    setText(""); follow.current = true;
    void run(() => store.send(message, presentation?.context));
  };
  const allText = state.turns.map(t => `You: ${t.question}\n\n${t.agent === "owner" ? "Owner" : `${agentLabel(state.agents.find(a => a.key === t.agent))} · AI`}: ${t.reply}${t.status === "stopped" ? "\n[Stopped]" : ""}`).join("\n\n");
  const copy = (value: string) => run(() => navigator.clipboard.writeText(value), "Copied");
  const exportThread = () => {
    const url = URL.createObjectURL(new Blob([allText], { type: "text/markdown;charset=utf-8" }));
    const anchor = document.createElement("a"); anchor.href = url; anchor.download = `${elementId ?? "model"}-discussion.md`; anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000); setMenu(false);
  };
  const makeSource = async () => {
    if (!source) return;
    setSaving(true);
    await run(async () => {
      const project = await mcp.callToolJson<{ project_key: string; project_path: string }>("get_project_info", {});
      const identity = { project_key: project.project_key, project_path: project.project_path };
      const allocated = await mcp.callToolJson<{ id: string; status?: string; message?: string }>("allocate_id", { ...identity, prefix: "SRC" });
      if (!allocated.id) throw new Error(allocated.message ?? "Could not allocate a source ID");
      const result = await mcp.callToolJson<{ status?: string; message?: string }>("write_element", {
        ...identity, intent: "create", id: allocated.id, aspect: "sources", element_type: "source", title: source.title,
        content: source.content, status: "draft", derived_from: [],
      });
      if (result.status === "error") throw new Error(result.message ?? "Could not save source");
      setSource(null); setNotice(`Source ${allocated.id} created`);
    });
    setSaving(false);
  };
  const stopVoice = () => {
    voiceCapture.current?.controller.abort(); voiceCapture.current?.recording?.cancel(); voiceCapture.current = null; setVoicePhase("idle");
  };
  const beginVoice = async () => {
    if (!presentation?.voice || !voiceReady || voiceCapture.current || state.busy) return;
    const capture: VoiceCapture = { controller: new AbortController() };
    voiceCapture.current = capture; setVoicePhase("listening");
    try {
      const recording = await presentation.voice.record(capture.controller.signal, () => finishVoice.current());
      if (capture.controller.signal.aborted) { recording.cancel(); return; }
      capture.recording = recording;
      if (capture.released) finishVoice.current();
    } catch (error) { if (!capture.controller.signal.aborted) { setNotice(String(error)); stopVoice(); } }
  };
  finishVoice.current = () => {
    const capture = voiceCapture.current;
    if (!capture || !presentation?.voice || capture.finishing) return;
    capture.released = true;
    setVoicePhase("transcribing");
    // Releasing the key/pointer can precede getUserMedia or AudioWorklet setup.
    // Finish once that setup resolves instead of silently discarding the hold.
    if (!capture.recording) return;
    capture.finishing = true;
    void (async () => {
      try {
        const audio = await capture.recording!.finish();
        if (capture.controller.signal.aborted) return;
        const result = await presentation.voice!.transcribe(audio, capture.controller.signal);
        if (capture.controller.signal.aborted) return;
        setText(result); setVoicePhase("asking");
        await store.send(result, presentation.context, capture.controller.signal);
      } catch (error) { if (!capture.controller.signal.aborted) setNotice(String(error)); }
      finally { if (voiceCapture.current === capture) { voiceCapture.current = null; setVoicePhase("idle"); } }
    })();
  };
  const suggested = presentation?.elementType === "requirement" || elementId?.startsWith("REQ-")
    ? ["Is it covered by tests?", "What depends on it?", "Why is it blocked?", "Which code implements it?"]
    : elementId?.startsWith("SRC-")
      ? ["Summarize this source", "Which requirements came from it?", "What needs clarification?"]
      : ["What does this element do?", "What depends on it?", "What needs clarification?", "Which code implements it?"];

  return <section data-spec-id="CON-136" data-testid="element-chat" className={`${styles.chat} element-chat`} aria-label="Element discussion">
    <header className={styles.header}>
      <div className={styles.identity}><span className={styles.elementChip} title={presentation?.title} data-status={presentation?.status}>{elementId ?? "Model"}</span><span className={styles.title}>{presentation?.title}</span>
        {presentation?.onPin && <button type="button" aria-label="Pin discussion" aria-pressed={presentation.pinned ?? false} onClick={presentation.onPin}>{presentation.pinned ? "Unpin" : "Pin"}</button>}</div>
      <div className={styles.controls}><label>Agent <select aria-label="Discussion agent" value={state.agent} disabled={!state.ready || state.busy} onChange={event => store.setAgent(event.target.value)}>
        {state.agents.map(agent => <option key={agent.key} value={agent.key}>{agentLabel(agent)}</option>)}
      </select></label><button type="button" disabled={!state.ready || state.busy} onClick={() => { follow.current = true; void run(() => store.newThread()); }}>New thread</button>
        <div className={styles.menu}><button type="button" aria-label="Discussion menu" aria-expanded={menu} onClick={() => setMenu(!menu)}>⋯</button>
          {menu && <div role="menu"><button role="menuitem" onClick={() => { void copy(allText); setMenu(false); }}>Copy all</button><button role="menuitem" onClick={exportThread}>Export</button></div>}</div></div>
    </header>
    <ul ref={transcript} className={styles.transcript} aria-live="polite" aria-busy={state.busy} onScroll={event => {
      const node = event.currentTarget; follow.current = node.scrollHeight - node.scrollTop - node.clientHeight < 40;
    }}>
      {(!state.ready || opening) && <li className={styles.empty}>Loading discussion…</li>}
      {state.ready && !opening && turns.length === 0 && <li className={styles.empty}><p>Discuss {elementId ?? "the model"} with the analyst.</p><div className={styles.suggestions}>{suggested.map(question => <button type="button" key={question} onClick={() => send(question)}>{question}</button>)}</div></li>}
      {turns.map(turn => <Fragment key={turn.turn_id}>
        <li className={styles.user}><div data-testid="element-chat-user">{turn.question}</div></li>
        <li className={styles.answer}><strong>{turn.agent === "owner" ? "Owner" : `${agentLabel(state.agents.find(a => a.key === turn.agent))} · AI`}</strong>
          {turn.reply ? <div data-testid="element-chat-assistant" className={styles.answerText}><References text={turn.reply} presentation={presentation} onLocation={openLocation}/></div> : turn.status === "running" ? <p role="status">Thinking…</p> : null}
          {turn.status === "running" && turn.reply && <span className={styles.cursor} aria-label="Streaming">▍</span>}
          {turn.status === "stopped" && <small>Stopped</small>}
          {turn.reply && turn.status !== "running" && turn.agent !== "owner" && <div className={styles.actions}>
            <button type="button" onClick={() => void copy(turn.reply)}>Copy</button>
            {(["up", "down"] as const).map(vote => <button type="button" key={vote} aria-label={`Thumbs ${vote}`} aria-pressed={turn.vote === vote} onClick={() => void run(() => store.vote(turn.turn_id, vote))}>{vote === "up" ? "👍" : "👎"}</button>)}
            <button type="button" onClick={() => setSource({ title: `Discussion about ${elementId ?? "the model"}`, content: `Discussion of ${elementId ?? "the model"}\n\n${allText}` })}>Make a source</button>
            {!state.busy && (turn.rung ?? -1) + 1 < state.ladderSize && <button type="button" onClick={() => void run(() => store.send(turn.question, presentation?.context, undefined, turn.agent, { rung: turn.rung ?? null }))}>Ask deeper</button>}
            {!state.isOwner && elementId && <button type="button" onClick={() => setOwnerQuestion({ question: "Should we adopt this recommendation?", options: "Adopt the recommendation\nKeep the current approach\nDiscuss alternatives", summary: allText })}>Ask owner</button>}
          </div>}
        </li>
      </Fragment>)}
    </ul>
    {(state.error || notice) && <p className={styles.notice} role="status">{notice || state.error}</p>}
    <form className={styles.composer} onSubmit={event => { event.preventDefault(); send(); }}>
      <textarea ref={composer} data-testid="element-chat-input" aria-label={uiText("cardDiscussPlaceholder")} placeholder="Ask a follow-up…" rows={1} value={text}
        onChange={event => setText(event.target.value)} onKeyDown={event => { if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); send(); } }}/>
      {presentation?.voice && micAllowed && <button type="button" aria-label="Hold to dictate a follow-up" aria-pressed={voicePhase === "listening"} disabled={!voiceReady || state.busy || voicePhase === "transcribing"} title={voiceReady ? "Hold to talk" : "Voice input is not available on this server"}
        onPointerDown={event => { event.preventDefault(); event.currentTarget.setPointerCapture(event.pointerId); void beginVoice(); }}
        onPointerUp={() => finishVoice.current()} onPointerCancel={stopVoice} onLostPointerCapture={() => { if (voiceCapture.current && !voiceCapture.current.released) stopVoice(); }}
        onKeyDown={event => { if ((event.key === " " || event.key === "Enter") && !event.repeat) { event.preventDefault(); void beginVoice(); } }}
        onKeyUp={event => { if (event.key === " " || event.key === "Enter") { event.preventDefault(); finishVoice.current(); } }}>🎙</button>}
      {state.busy || voicePhase !== "idle" ? <button type="button" data-testid="element-chat-stop" onClick={() => { void run(() => store.stop()); stopVoice(); }}>Stop</button>
        : <button data-testid="element-chat-send" disabled={!state.ready || !text.trim()}>{uiText("cardDiscussSend")}</button>}
      {voicePhase !== "idle" && <span role="status">{voicePhase === "listening" ? "Listening…" : voicePhase === "transcribing" ? "Transcribing…" : "Asking…"}</span>}
    </form>
    {source && <div className={styles.preview} role="dialog" aria-modal="true" aria-label="Source preview"><form onSubmit={event => { event.preventDefault(); void makeSource(); }}>
      <h3>Make a source</h3><label>Title<input aria-label="Source title" value={source.title} onChange={event => setSource({ ...source, title: event.target.value })}/></label>
      <label>Content<textarea aria-label="Source content" rows={10} value={source.content} onChange={event => setSource({ ...source, content: event.target.value })}/></label>
      <div><button type="button" disabled={saving} onClick={() => setSource(null)}>Cancel</button><button disabled={saving || !source.title.trim() || !source.content.trim()}>{saving ? "Creating…" : "Create source"}</button></div>
    </form></div>}
    {ownerQuestion && <div className={styles.preview} role="dialog" aria-modal="true" aria-label="Question to owner"><form onSubmit={event => {
      event.preventDefault(); setSaving(true);
      void run(async () => {
        const result = await store.askOwner(ownerQuestion.question, ownerQuestion.options.split("\n").map(option => option.trim()).filter(Boolean), ownerQuestion.summary);
        setOwnerQuestion(null); setNotice(`Question ${result.question_id} sent to the owner`);
      }).finally(() => setSaving(false));
    }}>
      <h3>Ask owner about {elementId}</h3>
      <label>Question<input aria-label="Owner question" value={ownerQuestion.question} onChange={event => setOwnerQuestion({ ...ownerQuestion, question: event.target.value })}/></label>
      <label>Summary<textarea aria-label="Discussion summary" rows={6} value={ownerQuestion.summary} onChange={event => setOwnerQuestion({ ...ownerQuestion, summary: event.target.value })}/></label>
      <label>Answer options, one per line<textarea aria-label="Owner answer options" rows={3} value={ownerQuestion.options} onChange={event => setOwnerQuestion({ ...ownerQuestion, options: event.target.value })}/></label>
      <div><button type="button" disabled={saving} onClick={() => setOwnerQuestion(null)}>Cancel</button><button disabled={saving || !ownerQuestion.question.trim() || !ownerQuestion.options.trim()}>Send to owner</button></div>
    </form></div>}
    {viewer && <div data-testid="code-viewer" role="dialog" aria-label={`${viewer.path}:${viewer.line}`}>
      <p><strong>{viewer.path}:{viewer.line}</strong> <button type="button" data-testid="code-viewer-close" onClick={() => setViewer(null)}>×</button></p>
      {viewer.error && <p role="alert">{viewer.error}</p>}
      <pre>{viewer.content.split("\n").map((t, i) => {
        const n = viewer.start + i;
        return <div key={n} data-testid={n === viewer.line ? "code-viewer-line-active" : "code-viewer-line"} data-line={n}
          style={n === viewer.line ? { background: "rgba(255, 213, 0, 0.35)" } : undefined}>{String(n).padStart(5)}  {t}</div>;
      })}</pre>
    </div>}
  </section>;
}

/** The card is also the shell's right-panel card (WID-115). */
export function ElementDiscuss({ elementId }: { elementId: string }) {
  const mcp = useMcp(), request = useElementChatRequest();
  const [open, setOpen] = useState(false);
  useEffect(() => { if (request?.elementId === elementId) setOpen(true); }, [request, elementId]);
  return <div data-spec-id="CON-043" data-testid="element-discuss">
    <button className="toolbar-btn" data-testid="element-discuss-button" aria-expanded={open} onClick={() => setOpen(value => !value)}>{uiText("cardDiscuss")}</button>
    {open && <ElementDiscussChat key={elementId} elementId={elementId} mcp={mcp}/>}
  </div>;
}
