/**
 * Batched `element_attributes` fetch with a per-id cache.
 *
 * `list_all_elements` no longer ships attributes; the graph profile pipeline
 * (`applyProfile` rows) asks for the ids it needs here. Ids requested in the
 * same task are coalesced into one `element_attributes` call, and an id that
 * was already answered is served from the cache.
 *
 * @implements REQ-050
 */
import type { ElementListClient } from "./elementList";

type Attrs = Record<string, unknown>;

const cache = new Map<string, Promise<Attrs>>();
let queue: Map<string, (attrs: Attrs) => void> | null = null;
let queueFail: Array<(e: unknown) => void> = [];

/** Attributes of `ids`, keyed by id; unknown ids map to `{}`. */
export async function fetchElementAttributes(
  mcp: ElementListClient,
  ids: string[],
): Promise<Record<string, Attrs>> {
  const entries = await Promise.all(
    [...new Set(ids)].map(async (id) => [id, await load(mcp, id)] as const),
  );
  return Object.fromEntries(entries);
}

function load(mcp: ElementListClient, id: string): Promise<Attrs> {
  const hit = cache.get(id);
  if (hit) return hit;
  const pending = new Promise<Attrs>((resolve, reject) => {
    if (!queue) {
      queue = new Map();
      queueFail = [];
      setTimeout(() => flush(mcp), 0);
    }
    queue.set(id, resolve);
    queueFail.push(reject);
  });
  pending.catch(() => {
    if (cache.get(id) === pending) cache.delete(id);
  });
  cache.set(id, pending);
  return pending;
}

function flush(mcp: ElementListClient): void {
  const batch = queue!;
  const fail = queueFail;
  queue = null;
  queueFail = [];
  mcp
    .callToolJson<{ attributes?: Record<string, Attrs> }>("element_attributes", {
      element_ids: [...batch.keys()],
    })
    .then((answer) => {
      for (const [id, resolve] of batch) resolve(answer.attributes?.[id] ?? {});
    })
    .catch((e) => fail.forEach((reject) => reject(e)));
}

/** Drop every cached attribute set — call wherever the model can have changed. */
export function invalidateElementAttributes(): void {
  cache.clear();
}
