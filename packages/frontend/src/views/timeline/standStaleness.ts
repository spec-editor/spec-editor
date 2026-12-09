/**
 * @implements REQ-045
 *
 * Whether the stand lags behind the last task closure. The stand is stale
 * when its last successful deploy is older than the last closure; with closed
 * tasks and no successful deploy at all it is stale too (the lag then runs
 * from the closure itself) — that is "stale", not "no data". The warning goes
 * away only once a successful deploy is newer than the last closure.
 */
const HOUR_MS = 3_600_000;

export interface StandStaleness {
  /** How far the stand lags behind the last closure, whole hours (rounded up,
   * at least 1 — a lag shows as at least an hour, never as "0 h"). */
  lagHours: number;
  /** Since when deploy does not pass: the moment of the first failed deploy
   * after the last successful one, when known. */
  brokenSince?: number;
}

export function standStaleness(input: {
  /** ms epoch of the last successful deploy; absent when there never was one. */
  lastDeployAt?: number;
  /** ms epoch of the last task closure; absent when no task was closed. */
  lastClosureAt?: number;
  /** ms epoch of the first deploy failure since the last success. */
  brokenSince?: number;
}): StandStaleness | null {
  const { lastDeployAt, lastClosureAt, brokenSince } = input;
  if (lastClosureAt === undefined) return null;
  if (lastDeployAt !== undefined && lastDeployAt >= lastClosureAt) return null;
  const lagMs = lastClosureAt - (lastDeployAt ?? lastClosureAt);
  return { lagHours: Math.max(1, Math.ceil(lagMs / HOUR_MS)), brokenSince };
}
