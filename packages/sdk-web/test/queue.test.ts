import { test } from "node:test";
import assert from "node:assert/strict";
import { enqueue, flushQueue, loadQueue, QUEUE_STORAGE_KEY, type QueuedRequest } from "../src/queue.ts";

class FakeStorage {
  private store = new Map<string, string>();
  getItem(key: string): string | null {
    return this.store.has(key) ? this.store.get(key)! : null;
  }
  setItem(key: string, value: string): void {
    this.store.set(key, value);
  }
}

function req(n: number): QueuedRequest {
  return { body: `body-${n}`, queuedAt: "t" };
}

test("enqueue: persists under the documented storage key", () => {
  const storage = new FakeStorage();
  enqueue(storage, req(1));
  const raw = storage.getItem(QUEUE_STORAGE_KEY);
  assert.ok(raw);
  assert.deepEqual(JSON.parse(raw!), [req(1)]);
});

test("enqueue: caps at 20 by dropping the OLDEST entries", () => {
  const storage = new FakeStorage();
  for (let i = 0; i < 25; i++) enqueue(storage, req(i));
  const items = loadQueue(storage);
  assert.equal(items.length, 20);
  assert.equal(items[0].body, "body-5"); // 0..4 dropped
  assert.equal(items[19].body, "body-24");
});

test("enqueue: cap is configurable", () => {
  const storage = new FakeStorage();
  for (let i = 0; i < 5; i++) enqueue(storage, req(i), 3);
  assert.equal(loadQueue(storage).length, 3);
});

test("flushQueue: drops items whose sender resolves true, keeps the rest, preserves order", () => {
  const storage = new FakeStorage();
  enqueue(storage, req(1));
  enqueue(storage, req(2));
  enqueue(storage, req(3));

  return flushQueue(storage, async (item) => item.body !== "body-2").then((outcome) => {
    assert.deepEqual(outcome, { flushed: 2, remaining: 1 });
    const remaining = loadQueue(storage);
    assert.deepEqual(remaining.map((i) => i.body), ["body-2"]);
  });
});

test("flushQueue: a throwing sender counts as failure and keeps the item queued", async () => {
  const storage = new FakeStorage();
  enqueue(storage, req(1));
  const outcome = await flushQueue(storage, async () => {
    throw new Error("network down");
  });
  assert.deepEqual(outcome, { flushed: 0, remaining: 1 });
});

test("flushQueue: empty queue is a no-op", async () => {
  const storage = new FakeStorage();
  const outcome = await flushQueue(storage, async () => true);
  assert.deepEqual(outcome, { flushed: 0, remaining: 0 });
});

test("loadQueue: tolerates corrupted JSON", () => {
  const storage = new FakeStorage();
  storage.setItem(QUEUE_STORAGE_KEY, "{not json");
  assert.deepEqual(loadQueue(storage), []);
});
