/**
 * @implements WID-064
 *
 * Maps the `pool_records_get` payload (`active`, `waiting`) into the model the
 * Agents screen (SCR-014) draws: the pool record each agent runs on, the
 * records waiting out a limit with their reset instant, and the records whose
 * credentials are broken as a state of their own. Only identifiers and
 * metadata are read — the payload carries no secrets and none are added.
 * An empty or missing pool yields an empty model, not an error.
 */

export interface ActivePoolRecord {
  role: string;
  provider: string;
  accountId: string;
  model: string;
}

/** A record parked until `disabledUntil` (ISO instant) by a limit. */
export interface LimitedPoolRecord {
  provider: string;
  accountId: string;
  model: string;
  disabledUntil: string | null;
  reason: string | null;
}

/** A record whose credentials do not work — not a limit, no countdown. */
export interface BrokenPoolRecord {
  provider: string;
  accountId: string;
  model: string;
  reason: string | null;
}

export interface PoolIndicatorModel {
  active: ActivePoolRecord[];
  limited: LimitedPoolRecord[];
  broken: BrokenPoolRecord[];
  empty: boolean;
}

function str(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function strOrNull(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function rows(value: unknown): Record<string, unknown>[] {
  if (!Array.isArray(value)) return [];
  return value.filter(
    (v): v is Record<string, unknown> => typeof v === "object" && v !== null,
  );
}

export function toPoolIndicatorModel(payload: unknown): PoolIndicatorModel {
  const data = (payload ?? {}) as Record<string, unknown>;
  const active = rows(data.active).map((r) => ({
    role: str(r.role),
    provider: str(r.provider),
    accountId: str(r.account_id),
    model: str(r.model),
  }));
  const limited: LimitedPoolRecord[] = [];
  const broken: BrokenPoolRecord[] = [];
  for (const r of rows(data.waiting)) {
    const base = {
      provider: str(r.provider),
      accountId: str(r.account_id),
      model: str(r.model),
    };
    if (r.state === "unusable") {
      broken.push({ ...base, reason: strOrNull(r.unusable_reason) });
    } else if (r.state === "parked") {
      limited.push({
        ...base,
        disabledUntil: strOrNull(r.disabled_until),
        reason: strOrNull(r.park_reason),
      });
    }
  }
  return {
    active,
    limited,
    broken,
    empty: active.length === 0 && limited.length === 0 && broken.length === 0,
  };
}
