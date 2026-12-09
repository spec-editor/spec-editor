/**
 * Single, coalesced reload channel for journal events on a page.
 *
 * @implements COM-395 @implements COM-396
 *
 * Journal events (see `useSseEvents`'s `onJournalEvent`) are accumulated
 * here instead of being handled by each subscriber individually. Events are
 * debounced (`DEBOUNCE_MS`), a cycle never starts while a previous one is
 * still running (in-flight guard), and a cycle only calls the subscribers
 * whose declared sources depend on the accumulated events' `kind`s — the
 * kind → source mapping is explicit (`KIND_PREFIX_TO_SOURCES`), not derived
 * from who happens to be subscribed.
 */

export type ReloadSource =
  | "elements"
  | "environments"
  | "gates"
  | "questions"
  | "breakpoints"
  | "delivery"
  | "economy";

/** Explicit, verifiable kind-prefix → source mapping (COM-396). */
const KIND_PREFIX_TO_SOURCES: Record<string, ReloadSource[]> = {
  element: ["elements"],
  relationship: ["elements"],
  environment: ["environments"],
  gate: ["gates"],
  question: ["questions"],
  breakpoint: ["breakpoints"],
  delivery: ["delivery"],
  economy: ["economy"],
};

function sourcesForKind(kind: string): ReloadSource[] {
  const prefix = kind.split("/")[0];
  return KIND_PREFIX_TO_SOURCES[prefix] ?? [];
}

const DEBOUNCE_MS = 2500;

type ReloadCallback = () => void | Promise<void>;

interface Subscription {
  sources: ReloadSource[];
  callback: ReloadCallback;
}

class JournalReloadChannel {
  private subscriptions = new Set<Subscription>();
  private pendingSources = new Set<ReloadSource>();
  private timer: ReturnType<typeof setTimeout> | null = null;
  private inFlight = false;
  private rerunNeeded = false;

  subscribe(sources: ReloadSource[], callback: ReloadCallback): () => void {
    const sub: Subscription = { sources, callback };
    this.subscriptions.add(sub);
    return () => {
      this.subscriptions.delete(sub);
    };
  }

  /** Feed a journal event into the channel; schedules (or extends) the
   * single debounced reload cycle for the page. */
  notify(event: { kind: string }): void {
    const sources = sourcesForKind(event.kind);
    if (sources.length === 0) return;
    sources.forEach((s) => this.pendingSources.add(s));
    this.scheduleCycle();
  }

  private scheduleCycle(): void {
    if (this.timer) return;
    this.timer = setTimeout(() => {
      this.timer = null;
      void this.runCycle();
    }, DEBOUNCE_MS);
  }

  private async runCycle(): Promise<void> {
    if (this.inFlight) {
      this.rerunNeeded = true;
      return;
    }
    const sources = this.pendingSources;
    if (sources.size === 0) return;
    this.pendingSources = new Set();
    this.inFlight = true;
    try {
      const callbacks = Array.from(this.subscriptions).filter((sub) =>
        sub.sources.some((s) => sources.has(s)),
      );
      await Promise.all(callbacks.map((sub) => sub.callback()));
    } finally {
      this.inFlight = false;
    }
    if (this.rerunNeeded || this.pendingSources.size > 0) {
      this.rerunNeeded = false;
      this.scheduleCycle();
    }
  }

  /** Test-only: drop all timers/subscriptions/state. */
  reset(): void {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    this.pendingSources = new Set();
    this.inFlight = false;
    this.rerunNeeded = false;
    this.subscriptions.clear();
  }
}

export const journalReloadChannel = new JournalReloadChannel();
