export const SESSION_STORAGE_KEY = "specEditor.sessionId";

export interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
}

function pad2(n: number): string {
  return n < 10 ? `0${n}` : String(n);
}

/** `s-<yyyymmdd>-<random>`, injectable clock/rng for deterministic tests. */
export function generateSessionId(now: Date = new Date(), random: () => number = Math.random): string {
  const yyyymmdd = `${now.getFullYear()}${pad2(now.getMonth() + 1)}${pad2(now.getDate())}`;
  const suffix = Math.floor(random() * 36 ** 6)
    .toString(36)
    .padStart(6, "0");
  return `s-${yyyymmdd}-${suffix}`;
}

/**
 * One session id per page load, persisted in `sessionStorage` so that
 * multiple captures on the same page session share `session_id`, and a
 * fresh tab/reload of a brand new session gets a new one.
 */
export function getOrCreateSessionId(
  storage: StorageLike | null | undefined,
  now: Date = new Date(),
  random: () => number = Math.random,
): string {
  if (storage) {
    try {
      const existing = storage.getItem(SESSION_STORAGE_KEY);
      if (existing) return existing;
      const created = generateSessionId(now, random);
      storage.setItem(SESSION_STORAGE_KEY, created);
      return created;
    } catch {
      // storage unavailable (privacy mode, quota, ...) — fall through
    }
  }
  return generateSessionId(now, random);
}
