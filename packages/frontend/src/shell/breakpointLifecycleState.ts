/**
 * shell/breakpointLifecycleState.ts — the Breakpoint record's
 * `lifecycle_state` field (FIE-022) and the persistence layer around it:
 * the enumerated values, the transition table every write is validated
 * against, how the value is stored on the record, and the ONE write that
 * detaches a breakpoint from the board.
 *
 * One module owns all four so they cannot drift apart: the enum the UI
 * renders labels from (`shell/breakpointRemoval.ts`), the guard that
 * decides whether a write is legal, the storage mapping that decides which
 * key the value survives a reload under, and the write itself.
 *
 * @implements FIE-022 — the field contract: the enumerated values
 * (`LIFECYCLE_STATES`: `active`, `obsolete`, `removed`), the capture
 * default (`DEFAULT_LIFECYCLE_STATE`), the validation (`isLifecycleState`,
 * `validateTransition`), the transition table (`ALLOWED_TRANSITIONS`:
 * `active` ⇄ `obsolete`, `active`|`obsolete` → `removed`, with `removed`
 * terminal — it maps to nothing, so no transition leaves it), the storage
 * mapping (`readLifecycleState`/`writeLifecycleState` — the value is
 * persisted and read back verbatim, `removed` included), the board-listing
 * rule (`isListedOnBoard` — only `active` and `obsolete` are listed, and
 * `removed` in no lifecycle filter) and the one-time
 * schema/constraint migration (`migrateLifecycleState`, which backfills the
 * default so the field is non-null on records that predate it).
 *
 * Every transition writes THAT FIELD AND NOTHING ELSE: the captured
 * context, dialogue transcript, binding candidates, occurrence history and
 * `captured_at` of the record are left exactly as they were, which is what
 * makes a transition loss-free and a removal a DETACH rather than a delete
 * (`shell/breakpointRemovedState.ts` renders the retained record).
 */

import type { McpClient } from "@/mcp/McpClient";

// ── the enum (FIE-022) ──────────────────────────────────────────────────

export const ACTIVE_LIFECYCLE_STATE = "active";
export const OBSOLETE_LIFECYCLE_STATE = "obsolete";
/** The terminal value a confirmed removal writes (CON-006/CON-011): the
 * record is retained in storage carrying it, and never listed on the
 * board. */
export const REMOVED_LIFECYCLE_STATE = "removed";

/** A retained record's `lifecycle_state` — every value the field may hold,
 * `removed` included. */
export type BreakpointRecordLifecycleState =
  | typeof ACTIVE_LIFECYCLE_STATE
  | typeof OBSOLETE_LIFECYCLE_STATE
  | typeof REMOVED_LIFECYCLE_STATE;

/** The field's enumerated values, in the order the spec lists them. */
export const LIFECYCLE_STATES: readonly BreakpointRecordLifecycleState[] = [
  ACTIVE_LIFECYCLE_STATE,
  OBSOLETE_LIFECYCLE_STATE,
  REMOVED_LIFECYCLE_STATE,
];

/** The two states a breakpoint can be in ON THE BOARD, and the only two the
 * reversible lifecycle entry toggles between — `removed` is not one of
 * them, because no entry ever targets a terminal state. */
export type BoardLifecycleState = Exclude<
  BreakpointRecordLifecycleState,
  typeof REMOVED_LIFECYCLE_STATE
>;

export const BOARD_LIFECYCLE_STATES: readonly BoardLifecycleState[] = [
  ACTIVE_LIFECYCLE_STATE,
  OBSOLETE_LIFECYCLE_STATE,
];

/**
 * Whether a record in `state` is LISTED on the Pipeline board (WID-019) under
 * the lifecycle filter `showObsolete` describes: `active` always, `obsolete`
 * only while the "Show obsolete" filter is on, and `removed` in neither — it
 * is retained in storage but never rendered in any lifecycle filter
 * (FIE-022/CON-011). One predicate, so no surface can decide board membership
 * its own way and start listing a removed record.
 */
export function isListedOnBoard(
  state: BreakpointRecordLifecycleState,
  showObsolete: boolean = false,
): boolean {
  if (state === ACTIVE_LIFECYCLE_STATE) return true;
  return state === OBSOLETE_LIFECYCLE_STATE && showObsolete;
}

/** The value every breakpoint is captured with. */
export const DEFAULT_LIFECYCLE_STATE: BreakpointRecordLifecycleState = ACTIVE_LIFECYCLE_STATE;

/** Whether `value` is one of the field's enumerated values — the validation
 * every read and every write goes through, so nothing outside the enum is
 * ever stored or rendered. */
export function isLifecycleState(value: unknown): value is BreakpointRecordLifecycleState {
  return typeof value === "string" && (LIFECYCLE_STATES as readonly string[]).includes(value);
}

// ── the transition table (FIE-022) ──────────────────────────────────────

/**
 * `current → the states it may move to`. `active` ⇄ `obsolete` is the
 * reversible pair, which is what makes "Mark obsolete" undoable by
 * "Restore"; both lead into `removed`, which is TERMINAL — it maps to
 * nothing, so no transition leaves it and no UI action can put a removed
 * record back on the board.
 */
export const ALLOWED_TRANSITIONS: Readonly<
  Record<BreakpointRecordLifecycleState, readonly BreakpointRecordLifecycleState[]>
> = {
  [ACTIVE_LIFECYCLE_STATE]: [OBSOLETE_LIFECYCLE_STATE, REMOVED_LIFECYCLE_STATE],
  [OBSOLETE_LIFECYCLE_STATE]: [ACTIVE_LIFECYCLE_STATE, REMOVED_LIFECYCLE_STATE],
  [REMOVED_LIFECYCLE_STATE]: [],
};

/** Whether `removed` — the one state nothing transitions out of. */
export function isTerminalLifecycleState(state: BreakpointRecordLifecycleState): boolean {
  return ALLOWED_TRANSITIONS[state].length === 0;
}

/** Whether `current → target` is one of `ALLOWED_TRANSITIONS`. Writing the
 * state a record already holds is not a transition (it is an idempotent
 * no-op for the caller), so it is not "allowed" here. */
export function isAllowedTransition(
  current: BreakpointRecordLifecycleState,
  target: BreakpointRecordLifecycleState,
): boolean {
  return ALLOWED_TRANSITIONS[current].includes(target);
}

/**
 * The guard every `lifecycle_state` write passes through; returns `target`
 * when the write is accepted.
 *
 * Throws when `target` is outside the enum, or when `current → target` is
 * not a declared transition — which is how `removed` stays terminal.
 * Writing the state the record is already in IS accepted, `removed` →
 * `removed` included, so a retried removal is safe.
 */
export function validateTransition(
  current: BreakpointRecordLifecycleState,
  target: unknown,
): BreakpointRecordLifecycleState {
  if (!isLifecycleState(target)) {
    throw new Error(
      `lifecycle_state must be one of ${LIFECYCLE_STATES.join("|")}, got ${JSON.stringify(target)}`,
    );
  }
  if (target !== current && !isAllowedTransition(current, target)) {
    throw new Error(`"${current}" → "${target}" is not an allowed breakpoint lifecycle_state transition`);
  }
  return target;
}

// ── the storage mapping ─────────────────────────────────────────────────

/** The key the state is persisted under on the breakpoint record. */
export const LIFECYCLE_STATE_FIELD = "lifecycle_state";

/** The key it used to be persisted under. Per REQ-010 this is not a runtime
 * fallback: only the one-time `migrateLifecycleState` still reads it, and
 * it is never written afresh. */
export const LEGACY_LIFECYCLE_FIELD = "lifecycle";

/** The persisted fields of a breakpoint record, as the shell holds them. */
export type BreakpointRecordFields = Record<string, unknown>;

/**
 * One record's stored state, returned VERBATIM when it is one of the
 * enumerated values — `removed` included, so a removed record reloads as
 * removed rather than as some other state.
 *
 * Reads `LIFECYCLE_STATE_FIELD` only: a record written before the field
 * existed carries neither key and reads as the capture default, and there
 * is no runtime fallback to the field's former name (REQ-010 — that is the
 * migration's job, below). A record must never vanish from the default view
 * because its row predates the field.
 */
export function readLifecycleState(
  fields: BreakpointRecordFields | null | undefined,
  fallback: BreakpointRecordLifecycleState = DEFAULT_LIFECYCLE_STATE,
): BreakpointRecordLifecycleState {
  const value = fields?.[LIFECYCLE_STATE_FIELD];
  return isLifecycleState(value) ? value : fallback;
}

/**
 * A copy of `fields` carrying `state` as its ONE lifecycle field — the
 * single-field write, which is why no failure can leave a partially removed
 * record (CON-012). Nothing else in `fields` is touched; a record still
 * carrying the legacy key has it cleared (`null`, which is how the storage
 * adapter drops a key when it merges fields) in the same write.
 */
export function writeLifecycleState(
  fields: BreakpointRecordFields | null | undefined,
  state: BreakpointRecordLifecycleState,
): BreakpointRecordFields {
  const next: BreakpointRecordFields = { ...(fields ?? {}) };
  next[LIFECYCLE_STATE_FIELD] = state;
  if (LEGACY_LIFECYCLE_FIELD in next) next[LEGACY_LIFECYCLE_FIELD] = null;
  return next;
}

/** Whether this record does not yet carry exactly one valid lifecycle
 * field: no `lifecycle_state` at all, or the legacy key alongside it. */
export function needsLifecycleStateMigration(fields: BreakpointRecordFields | null | undefined): boolean {
  const attrs = fields ?? {};
  return !isLifecycleState(attrs[LIFECYCLE_STATE_FIELD]) || LEGACY_LIFECYCLE_FIELD in attrs;
}

/**
 * Normalize one record to exactly one `lifecycle_state` — the schema half
 * of the field's migration, which is also what makes the field non-null and
 * enumerated for every stored record (its constraint).
 *
 * Run once, explicitly, in place of a standing runtime fallback (REQ-010);
 * this is the only code that still reads `LEGACY_LIFECYCLE_FIELD`.
 * Idempotent and value-preserving: a record keeps the state it already
 * reads as — any of `LIFECYCLE_STATES`, `removed` included — it is only
 * moved under the current key, with the legacy one dropped. A record
 * carrying no lifecycle value at all is backfilled with
 * `DEFAULT_LIFECYCLE_STATE`. Every other field is carried over untouched.
 */
export function migrateLifecycleState(
  fields: BreakpointRecordFields | null | undefined,
): BreakpointRecordFields {
  const attrs = fields ?? {};
  const current = attrs[LIFECYCLE_STATE_FIELD];
  if (isLifecycleState(current)) return writeLifecycleState(attrs, current);
  const legacy = attrs[LEGACY_LIFECYCLE_FIELD];
  return writeLifecycleState(attrs, isLifecycleState(legacy) ? legacy : DEFAULT_LIFECYCLE_STATE);
}

// ── the write ───────────────────────────────────────────────────────────

/** The one endpoint a removal writes through: it takes no state argument —
 * there is exactly one thing it does — and writes `lifecycle_state` and
 * nothing else. */
export const REMOVE_TOOL = "breakpoint_remove";

/** Decider identity for a lifecycle change made from the web UI (lifecycle
 * is the owner's verdict, so the endpoint rejects agent/policy callers). */
export const DEFAULT_DECIDER = "human:web";

/** The slice of the MCP client this module uses, so a caller (and a test)
 * can hand in any transport. The live `McpClient` satisfies it. */
export type BreakpointLifecycleClient = Pick<McpClient, "callToolJson">;

/** What the endpoint answers a removal with. */
interface RemovePayload {
  id?: string;
  lifecycle?: string;
  previous?: string;
  changed?: boolean;
  error?: string;
  error_kind?: string;
  retryable?: boolean;
}

/** A refused or failed write, typed so the caller knows whether to offer
 * CON-012's "Retry": everything but a refusal (unknown id, an illegal
 * transition, an agent/policy caller) could land on a second attempt. */
export class BreakpointLifecycleWriteError extends Error {
  readonly retryable: boolean;

  constructor(message: string, retryable: boolean) {
    super(message);
    this.name = "BreakpointLifecycleWriteError";
    this.retryable = retryable;
  }
}

/** The outcome of a successful removal. */
export interface BreakpointRemoved {
  id: string;
  /** Always `removed` — what the record now holds. */
  lifecycleState: typeof REMOVED_LIFECYCLE_STATE;
  /** The state it was in before, as the endpoint reports it. */
  previous: BreakpointRecordLifecycleState;
  /** `false` when the record was already `removed` — the idempotent no-op,
   * which is a SUCCESS: a retry of a write that had in fact landed applies
   * the removal outcome (CON-011) rather than reporting a failure. */
  changed: boolean;
}

/** The persistence layer's write surface. */
export interface BreakpointLifecycleStore {
  /**
   * Detach breakpoint `id` from the board: ONE update writing
   * `lifecycle_state = removed` (FIE-022) and no other field, so a failure
   * can never leave a partially removed record. Idempotent — an
   * already-`removed` record resolves as success with `changed: false`, so
   * re-running the same write after a failure is safe.
   *
   * Rejects with a `BreakpointLifecycleWriteError` when the write did not
   * land, carrying the retry verdict CON-012's error affordance needs.
   */
  removeBreakpoint: (id: string) => Promise<BreakpointRemoved>;
}

/** The persistence layer bound to one client — `removeBreakpoint(id)` is
 * the whole write surface a removal needs. */
export function createBreakpointLifecycleStore(
  client: BreakpointLifecycleClient | null,
  by: string = DEFAULT_DECIDER,
): BreakpointLifecycleStore {
  return {
    async removeBreakpoint(id: string): Promise<BreakpointRemoved> {
      if (!client) {
        throw new BreakpointLifecycleWriteError(`No MCP client to remove ${id}`, true);
      }
      let payload: RemovePayload | null;
      try {
        payload = await client.callToolJson<RemovePayload>(REMOVE_TOOL, { id, by });
      } catch (error) {
        // The call never came back, so whether the write landed is unknown —
        // and the write is idempotent, so a retry settles it either way.
        throw new BreakpointLifecycleWriteError(
          error instanceof Error ? error.message : `Failed to remove ${id}`,
          true,
        );
      }
      if (!payload || payload.error) {
        const message = payload?.error || `Failed to remove ${id}`;
        // A refusal would be refused identically; anything else — a storage
        // failure, an untyped payload — stays retryable, because leaving a
        // removal with no way forward is worse than a retry that fails again.
        const refused = payload?.retryable === false || payload?.error_kind === "rejected";
        throw new BreakpointLifecycleWriteError(message, !refused);
      }
      const settled = payload.lifecycle;
      if (isLifecycleState(settled) && settled !== REMOVED_LIFECYCLE_STATE) {
        throw new BreakpointLifecycleWriteError(
          `${id} is "${settled}" after the removal write, not "${REMOVED_LIFECYCLE_STATE}"`,
          true,
        );
      }
      const previous = readPreviousState(payload.previous);
      return {
        id: payload.id ?? id,
        lifecycleState: REMOVED_LIFECYCLE_STATE,
        previous,
        // A record already `removed` reports `changed: false`; a payload
        // that leaves the flag out is read as the write having moved it.
        changed: payload.changed ?? previous !== REMOVED_LIFECYCLE_STATE,
      };
    },
  };
}

function readPreviousState(value: unknown): BreakpointRecordLifecycleState {
  return isLifecycleState(value) ? value : DEFAULT_LIFECYCLE_STATE;
}
