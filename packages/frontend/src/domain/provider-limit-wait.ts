import { uiText } from "@/config/uiPresentation";
/**
 * @implements WID-043
 *
 * The role-level "waiting out a provider limit" state, and the two pure
 * functions that turn it into the text the Agents inspector (SCR-014) and the
 * compact engine strip show. A role paused by COM-088 is neither erroring nor
 * blocked — nothing failed and no attempt was spent — so it needs a state of
 * its own, and this module is where its wording lives so both surfaces say
 * exactly the same thing.
 *
 * The source of truth is the journal pair COM-088 writes:
 * `provider/rate_limited` when the pause starts and `provider/resumed` when it
 * lifts. Both kinds carry the same payload shape (role, provider, model,
 * reason, reset_at, paused_until, task_id, estimated), so `toProviderLimitWait`
 * reads either one and the caller only has to know whether the wait begins or
 * ends — which is what keeps the indicator self-clearing: a `resumed` event
 * removes the role's entry, with no refetch and no reload.
 *
 * `estimated` is the provider's own admission that it never told us when the
 * limit resets and the reset instant was backed off to (COM-087); the label
 * prefixes such a time with "≈" rather than pretending it is exact.
 */

/** Journal kind COM-088 writes when a role's limit pause starts. */
export const PROVIDER_RATE_LIMITED_KIND = "provider/rate_limited";

/** Journal kind COM-088 writes when that pause lifts. */
export const PROVIDER_RESUMED_KIND = "provider/resumed";

/**
 * `LimitReason` (COM-087), as the journal payload spells it. `weekly_limit` is
 * the second subscription window COM-294 tells apart from the five-hour one.
 */
export type ProviderLimitReason =
  | "session_limit"
  | "weekly_limit"
  | "rate_limit"
  | "overloaded";

/** Human wording for the reason, for the indicator's tooltip. */
const REASON_LABEL: Record<ProviderLimitReason, string> = {
  session_limit: uiText("limitSession"),
  weekly_limit: uiText("limitWeekly"),
  rate_limit: uiText("limitRate"),
  overloaded: uiText("limitOverloaded"),
};

/** One role waiting out one provider limit. */
export interface ProviderLimitWait {
  role: string;
  provider: string;
  model: string;
  reason: ProviderLimitReason;
  /** ISO instant the provider said the limit resets. */
  resetAt: string;
  /** ISO instant the role is handed tasks again — `resetAt` + the guard. */
  pausedUntil?: string;
  /** The task that hit the limit and was requeued, if the event named one. */
  taskId?: string;
  /** `true` when `resetAt` was backed off to rather than reported. */
  estimated: boolean;
}

/** A pause event read off the journal stream: the wait, and whether it starts. */
export interface ProviderLimitWaitEvent {
  wait: ProviderLimitWait;
  /** `true` for `provider/rate_limited`, `false` for `provider/resumed`. */
  waiting: boolean;
}

/** The shape `mcp/useSseEvents.ts` delivers, narrowed to what is read here. */
interface JournalRecord {
  kind: string;
  payload?: Record<string, string | number | boolean | null | undefined>;
}

function text(value: unknown): string | undefined {
  return typeof value === "string" && value.length > 0 ? value : undefined;
}

function isReason(value: unknown): value is ProviderLimitReason {
  return typeof value === "string" && value in REASON_LABEL;
}

/**
 * Read a `provider/rate_limited` or `provider/resumed` record; `null` for
 * every other journal kind and for a pause event too incomplete to show
 * (no role, no reset instant, or a reason this module has no wording for).
 */
export function toProviderLimitWait(record: JournalRecord): ProviderLimitWaitEvent | null {
  const waiting = record.kind === PROVIDER_RATE_LIMITED_KIND;
  if (!waiting && record.kind !== PROVIDER_RESUMED_KIND) return null;

  const payload = record.payload ?? {};
  const role = text(payload.role);
  const resetAt = text(payload.reset_at);
  if (!role || !resetAt || !isReason(payload.reason)) return null;

  return {
    waiting,
    wait: {
      role,
      provider: text(payload.provider) ?? "",
      model: text(payload.model) ?? "",
      reason: payload.reason,
      resetAt,
      pausedUntil: text(payload.paused_until),
      taskId: text(payload.task_id),
      estimated: payload.estimated === true,
    },
  };
}

/**
 * "waiting for the limit to reset until HH:MM" in the user's own local time, with "≈"
 * before the time when the reset instant is only an estimate.
 */
export function providerLimitWaitLabel(wait: ProviderLimitWait): string {
  const at = new Date(wait.resetAt);
  const time = Number.isNaN(at.getTime())
    ? wait.resetAt
    : at.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  return uiText("limitWaitUntil", { time: `${wait.estimated ? "≈" : ""}${time}` });
}

/** The tooltip: the provider, the model and why it refused. */
export function providerLimitWaitTooltip(wait: ProviderLimitWait): string {
  const parts = [wait.provider, wait.model].filter((part) => part.length > 0);
  parts.push(REASON_LABEL[wait.reason]);
  return parts.join(" · ");
}
