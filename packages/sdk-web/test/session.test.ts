import { test } from "node:test";
import assert from "node:assert/strict";
import { generateSessionId, getOrCreateSessionId, SESSION_STORAGE_KEY } from "../src/session.ts";

class FakeStorage {
  private store = new Map<string, string>();
  getItem(key: string): string | null {
    return this.store.has(key) ? this.store.get(key)! : null;
  }
  setItem(key: string, value: string): void {
    this.store.set(key, value);
  }
}

test("generateSessionId: format s-<yyyymmdd>-<random>", () => {
  const id = generateSessionId(new Date(2026, 8, 19), () => 0.5);
  assert.match(id, /^s-20260919-[0-9a-z]{6}$/);
});

test("generateSessionId: pads month/day", () => {
  const id = generateSessionId(new Date(2026, 0, 5), () => 0);
  assert.ok(id.startsWith("s-20260105-"));
});

test("getOrCreateSessionId: creates once, reuses on subsequent calls (per page session)", () => {
  const storage = new FakeStorage();
  const first = getOrCreateSessionId(storage, new Date(2026, 8, 19), () => 0.1);
  const second = getOrCreateSessionId(storage, new Date(2026, 8, 19), () => 0.9);
  assert.equal(first, second);
  assert.equal(storage.getItem(SESSION_STORAGE_KEY), first);
});

test("getOrCreateSessionId: degrades to an in-memory id when storage is unavailable", () => {
  const throwing = {
    getItem(): string {
      throw new Error("blocked");
    },
    setItem(): void {
      throw new Error("blocked");
    },
  };
  const id = getOrCreateSessionId(throwing, new Date(2026, 8, 19), () => 0.5);
  assert.match(id, /^s-20260919-/);
});

test("getOrCreateSessionId: works with no storage at all", () => {
  const id = getOrCreateSessionId(null, new Date(2026, 8, 19), () => 0.5);
  assert.match(id, /^s-20260919-/);
});
