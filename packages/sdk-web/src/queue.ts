export const QUEUE_STORAGE_KEY = "specEditor.breakpoints.queue";
export const DEFAULT_QUEUE_CAP = 20;

export interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
}

export interface QueuedRequest {
  /** The exact JSON body that failed to send — replayed as-is. */
  body: string;
  queuedAt: string;
}

export function loadQueue(storage: StorageLike): QueuedRequest[] {
  try {
    const raw = storage.getItem(QUEUE_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

export function saveQueue(storage: StorageLike, items: QueuedRequest[]): void {
  try {
    storage.setItem(QUEUE_STORAGE_KEY, JSON.stringify(items));
  } catch {
    // storage full or unavailable — drop silently, capture already happened client-side
  }
}

/** Appends `item`, trimming the OLDEST entries first once over `cap`. */
export function enqueue(storage: StorageLike, item: QueuedRequest, cap: number = DEFAULT_QUEUE_CAP): QueuedRequest[] {
  const items = loadQueue(storage);
  items.push(item);
  while (items.length > cap) {
    items.shift();
  }
  saveQueue(storage, items);
  return items;
}

/**
 * Attempts to resend every queued item via `sender`. Items whose sender
 * call resolves truthy are dropped; the rest stay queued, in their
 * original relative order, for the next flush attempt.
 */
export async function flushQueue(
  storage: StorageLike,
  sender: (item: QueuedRequest) => Promise<boolean>,
): Promise<{ flushed: number; remaining: number }> {
  const items = loadQueue(storage);
  if (items.length === 0) return { flushed: 0, remaining: 0 };

  const remaining: QueuedRequest[] = [];
  let flushed = 0;
  for (const item of items) {
    let ok = false;
    try {
      ok = await sender(item);
    } catch {
      ok = false;
    }
    if (ok) {
      flushed++;
    } else {
      remaining.push(item);
    }
  }
  saveQueue(storage, remaining);
  return { flushed, remaining: remaining.length };
}
