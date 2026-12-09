"use client";

/** Shared, journal-backed threads survive card/tab unmounts while a turn runs.
 * @implements CON-044
 * @implements CON-136
 */
import type { McpClient } from "@/mcp/McpClient";

export type DiscussClient = Pick<McpClient, "callToolJson">;
export type DiscussAgent = { key: string; role: string; name: string };
export type DiscussTurn = {
  turn_id: string; question: string; reply: string; agent: string;
  status: string; ts?: string; rung?: number | null; vote?: "up" | "down";
};
export type DiscussState = {
  ready: boolean; busy: boolean; thread: string; agent: string;
  agents: DiscussAgent[]; turns: DiscussTurn[]; error: string | null;
  isOwner: boolean;
  ladderSize: number;
};
export function agentLabel(agent: DiscussAgent | undefined): string {
  if (agent?.role === "agent-1" || agent?.role === "analyst") return "Analyst";
  if (agent?.role === "analysis-coordinator") return "Product manager";
  return agent?.name ?? "Analyst";
}

export class ElementDiscussStore {
  private listeners = new Set<() => void>();
  private loading: Promise<void> | null = null;
  private active: { id: string; controller: AbortController } | null = null;
  private state: DiscussState;
  private shown = false;
  constructor(readonly mcp: DiscussClient, readonly elementId: string | null) {
    this.state = { ready: false, busy: false, thread: elementId ?? "@model", agent: "", agents: [], turns: [], error: null, isOwner: true, ladderSize: 0 };
  }
  snapshot = () => this.state;
  /** @implements REQ-099 — a thread opened ahead of its first subscriber is not reloaded on that subscribe. */
  subscribe = (listener: () => void) => {
    const reopening = this.shown && this.listeners.size === 0 && this.state.ready && !this.state.busy;
    this.shown = true;
    this.listeners.add(listener); void this.load(reopening).catch(() => {});
    return () => { this.listeners.delete(listener); };
  };
  private update(next: Partial<DiscussState>) {
    this.state = { ...this.state, ...next };
    for (const listener of this.listeners) listener();
  }
  private async command<T>(command: string, args: Record<string, unknown> = {}, signal?: AbortSignal): Promise<T> {
    const result = await this.mcp.callToolJson<T & { status?: string; message?: string }>("spec_editor_system",
      { command, element_id: this.elementId, ...args }, signal ? { signal } : undefined);
    if (result.status === "error") throw new Error(result.message ?? "Discuss failed");
    return result;
  }
  load(refresh = false): Promise<void> {
    // A reopened card may already be refreshing its journal snapshot. New
    // turns must wait for it, or that snapshot can erase the running turn.
    if (this.loading) return this.loading;
    if (this.state.ready && (!refresh || this.state.busy)) return Promise.resolve();
    if (!this.loading) this.loading = openChat(this.mcp, this.elementId).then((opened) => {
      const thread = opened, registry = opened, viewer = opened;
      const agents = registry.agents ?? [];
      const analyst = agents.find(a => a.role === "agent-1" || a.role === "analyst");
      // A saved turn may name an agent the registry no longer has.
      const last = agents.find(a => a.key === thread.turns.filter(turn => turn.agent !== "owner").at(-1)?.agent);
      this.update({ ready: true, thread: thread.thread, turns: thread.turns, agents,
        agent: last?.key ?? analyst?.key ?? agents[0]?.key ?? "", error: null, isOwner: viewer.is_owner, ladderSize: viewer.ladder_size });
    }).catch(error => { this.update({ error: String(error) }); throw error; }).finally(() => { this.loading = null; });
    // The UI also reads the error; subscribing must not produce an unhandled rejection.
    void this.loading.catch(() => {});
    return this.loading;
  }
  setAgent(agent: string) { this.update({ agent }); }
  async newThread() {
    await this.load();
    if (this.state.busy) return;
    const result = await this.command<{ thread: string }>("chat_new_thread");
    this.update({ thread: result.thread, turns: [], error: null });
  }
  async stop() {
    if (!this.active) return;
    const id = this.active.id;
    let requested = false;
    // Stop can arrive while the server is still assembling this turn's context.
    while (this.active?.id === id) {
      if (!requested) requested = (await this.command<{ stopped: boolean }>("chat_stop", { turn_id: id })).stopped;
      await new Promise(resolve => setTimeout(resolve, 100));
    }
  }
  async send(message: string, context?: unknown, signal?: AbortSignal, agent?: string, deeper?: { rung: number | null }) {
    if (!message.trim()) return;
    await this.load();
    if (this.active) throw new Error("Wait for the current answer or stop it before asking again.");
    if (signal?.aborted) return;
    const id = crypto.randomUUID(), controller = new AbortController();
    const selectedAgent = agent ?? this.state.agent;
    if (!selectedAgent) throw new Error("No discussion agent is configured.");
    const history = this.state.turns.flatMap(t => [
      { role: "user", content: t.question }, ...(t.reply ? [{ role: "assistant", content: t.reply }] : []),
    ]);
    const turn: DiscussTurn = { turn_id: id, question: message, reply: "", agent: selectedAgent, status: "running" };
    this.active = { id, controller };
    this.update({ agent: selectedAgent, busy: true, error: null, turns: [...this.state.turns, turn] });
    const change = (value: Partial<DiscussTurn>) => this.update({ turns: this.state.turns.map(t => t.turn_id === id ? { ...t, ...value } : t) });
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const progress = await this.command<{ status: string; reply: string }>("chat_progress", { turn_id: id }, controller.signal);
        if (!controller.signal.aborted && progress.reply) change({ reply: progress.reply });
      } catch { /* The final chat response reports transport/provider errors. */ }
      if (!controller.signal.aborted) timer = setTimeout(() => { void poll(); }, 100);
    };
    timer = setTimeout(() => { void poll(); }, 100);
    const stop = () => { void this.stop().catch(error => this.update({ error: String(error) })); };
    signal?.addEventListener("abort", stop, { once: true });
    try {
      const result = await this.command<{ status: string; reply?: string; rung?: number }>("chat", {
        agent: selectedAgent, message, history, thread: this.state.thread, turn_id: id, context,
        ...(deeper ? { ask_deeper: true, rung: deeper.rung } : {}),
      });
      change({ reply: result.reply ?? this.state.turns.find(t => t.turn_id === id)?.reply ?? "", status: result.status, rung: result.rung });
    } catch (error) {
      change({ status: "error" }); this.update({ error: error instanceof Error ? error.message : String(error) });
      throw error;
    } finally {
      controller.abort(); clearTimeout(timer); signal?.removeEventListener("abort", stop);
      this.active = null; this.update({ busy: false });
    }
  }
  async vote(turn_id: string, vote: "up" | "down") {
    await this.command("chat_feedback", { turn_id, vote });
    this.update({ turns: this.state.turns.map(t => t.turn_id === turn_id ? { ...t, vote } : t) });
  }
  async askOwner(question: string, options: string[], summary: string) {
    return this.command<{ question_id: string }>("chat_ask_owner", { question, options, summary, agent: this.state.agent, thread: this.state.thread });
  }
  async refreshOwnerAnswers() {
    if (!this.state.ready || this.state.busy || this.state.isOwner) return;
    const thread = this.state.thread;
    const loaded = await this.command<{ turns: DiscussTurn[] }>("chat_thread", { thread });
    if (this.state.thread === thread && !this.state.busy && loaded.turns.length !== this.state.turns.length) this.update({ turns: loaded.turns });
  }
}

interface ChatOpen {
  threads: Record<string, { thread: string; turns: DiscussTurn[] }>;
  agents?: DiscussAgent[]; is_owner: boolean; ladder_size: number;
}
type OpenWaiter = { id: string; done: (open: ChatOpen) => void; fail: (error: unknown) => void };
const openQueues = new WeakMap<DiscussClient, OpenWaiter[]>();

/**
 * Stores that open together share one `chat_open` call (REQ-099): the screen
 * calls spec_editor_system once at load, not once per card and command.
 * @implements REQ-099
 */
function openChat(mcp: DiscussClient, id: string | null): Promise<{ thread: string; turns: DiscussTurn[] } & Omit<ChatOpen, "threads">> {
  const key = id ?? "@model";
  return new Promise((resolve, reject) => {
    let queue = openQueues.get(mcp);
    if (!queue) {
      const waiting: OpenWaiter[] = queue = [];
      openQueues.set(mcp, waiting);
      queueMicrotask(() => {
        openQueues.delete(mcp);
        const ids = [...new Set(waiting.map((w) => w.id))];
        mcp.callToolJson<ChatOpen & { status?: string; message?: string }>("spec_editor_system", { command: "chat_open", element_ids: ids })
          .then((r) => {
            if (r.status === "error") throw new Error(r.message ?? "Discuss failed");
            for (const w of waiting) w.done(r);
          })
          .catch((e) => { for (const w of waiting) w.fail(e); });
      });
    }
    queue.push({
      id: key, fail: reject,
      done: (open) => resolve({ ...open, ...open.threads[key] }),
    });
  });
}

const stores = new WeakMap<DiscussClient, Map<string | null, ElementDiscussStore>>();
export function elementDiscussStore(mcp: DiscussClient, elementId: string | null) {
  let project = stores.get(mcp);
  if (!project) { project = new Map(); stores.set(mcp, project); }
  let store = project.get(elementId);
  if (!store) { store = new ElementDiscussStore(mcp, elementId); project.set(elementId, store); }
  return store;
}
