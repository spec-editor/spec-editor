/**
 * Per-element, coalesced SSE reload channel for view cards.
 *
 * @implements COM-515
 *
 * Unlike `journalReloadChannel` (page-wide sources, ~2.5s debounce), this
 * channel routes each journal event only to the subscribers whose
 * `elementId` appears in that event's `elements` list, and coalesces a
 * burst into a single notification every `WINDOW_MS` (500ms) — so a stream
 * of 10 events/s produces at most 2 redraws/s per card (COM-515 AC-1),
 * instead of one redraw per event.
 */

const WINDOW_MS = 500;
// Flushes are also spaced apart, so a sustained burst stays under 2/s even
// with timer and network jitter (COM-515 AC-2).
const MIN_GAP_MS = WINDOW_MS;

type UpdateCallback = () => void;

class ElementUpdateChannel {
  private subscribers = new Map<string, Set<UpdateCallback>>();
  private pendingElements = new Set<string>();
  private timer: ReturnType<typeof setTimeout> | null = null;
  private lastFlush = -Infinity;

  subscribe(elementId: string, callback: UpdateCallback): () => void {
    let set = this.subscribers.get(elementId);
    if (!set) {
      set = new Set();
      this.subscribers.set(elementId, set);
    }
    set.add(callback);
    return () => {
      set!.delete(callback);
      if (set!.size === 0) this.subscribers.delete(elementId);
    };
  }

  /** Feed a journal event's mentioned elements into the channel. */
  apply_journal_event(event: { elements: string[] }): void {
    this.notify(event.elements);
  }

  notify(elements: string[]): void {
    for (const id of elements) {
      if (this.subscribers.has(id)) this.pendingElements.add(id);
    }
    if (this.pendingElements.size === 0) return;
    if (this.timer) return;
    const delay = Math.max(WINDOW_MS, this.lastFlush + MIN_GAP_MS - Date.now());
    this.timer = setTimeout(() => {
      this.timer = null;
      this.lastFlush = Date.now();
      const ids = this.pendingElements;
      this.pendingElements = new Set();
      for (const id of ids) {
        this.subscribers.get(id)?.forEach((cb) => cb());
      }
    }, delay);
  }

  /** Test-only: drop all timers/subscribers/state. */
  reset(): void {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    this.lastFlush = -Infinity;
    this.pendingElements = new Set();
    this.subscribers.clear();
  }
}

export const elementUpdateChannel = new ElementUpdateChannel();
