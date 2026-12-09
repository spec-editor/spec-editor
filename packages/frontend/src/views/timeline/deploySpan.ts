/**
 * @implements WID-038
 *
 * Where a deploy's capsule on its environment lane starts and ends, and what
 * it is captioned with. A deploy reaches the Timeline as a single
 * `deployment/recorded` journal event, but it is not an instant: the artifact
 * was built at `built_at` and went live at `deployed_at`, so the capsule
 * spans build → live and the eye reads a deploy's duration instead of a point
 * marker that says only "something happened here".
 *
 * A record with no confirmed build (`built_at` absent — the older writer of
 * WID-036) has no span of its own, so it resolves to `start === end`: the
 * widget still draws it as a capsule, at its minimum width, rather than
 * inventing a duration the journal never recorded.
 *
 * The caption is the version plus the SHORTENED build hash, which is the only
 * form that fits a capsule; the full hash stays available through the detail
 * card/panel (WID-041). A record whose `version` is null — the journal is full
 * of them — is captioned with the hash alone rather than with an empty string.
 *
 * Records the environment lanes cannot place at all (no parsable time) are
 * returned as `null` by `deployCapsuleFromRecorded`, so they end up in the
 * screen's "No time" bucket instead of being drawn at epoch 0.
 */
import type { TimelineDeployCapsule } from "./TimelineCapsules";

/** The journal event a deploy comes from (`src/journal/models.py`), narrowed
 * to the fields the environment lanes read. */
export interface DeploymentRecordedRecord {
  kind: string;
  /** Journal write time, ISO 8601 — the fallback "live" moment for a record
   * without its own `deployed_at`. */
  ts: string;
  payload?: {
    deployment_id?: string | null;
    environment?: string | null;
    version?: string | null;
    /** Build artifact hash; shortened for the caption. */
    bundle_hash?: string | null;
    /** Deployed commit — the caption's hash when there is no bundle hash. */
    commit?: string | null;
    /** When the artifact was built, ISO 8601: the capsule's left edge. */
    built_at?: string | null;
    /** When it went live, ISO 8601: the capsule's right edge. */
    deployed_at?: string | null;
  } | null;
}

export const DEPLOYMENT_RECORDED_KIND = "deployment/recorded";

/** Characters of a build hash kept in a capsule caption — the usual short-sha
 * length, enough to identify a build by eye and to grep the journal for. */
const SHORT_BUILD_HASH_CHARS = 7;

/** Lane key for a record that names no environment: a deploy still belongs on
 * some environment lane, and dropping it would hide it entirely. */
const UNKNOWN_ENVIRONMENT = "unknown";

export function shortBuildHash(hash: string | null | undefined): string | undefined {
  if (!hash) return undefined;
  return hash.slice(0, SHORT_BUILD_HASH_CHARS);
}

/** `"1.4.0 (bd03074)"`, the hash alone when the version is missing, the
 * version alone when the build is unconfirmed, and the deploy's own id when
 * the journal recorded neither — never an empty caption. */
export function deployCapsuleLabel(deploy: {
  id?: string;
  version?: string | null;
  buildHash?: string | null;
}): string {
  const hash = shortBuildHash(deploy.buildHash);
  const version = deploy.version?.trim() || undefined;
  if (version && hash) return `${version} (${hash})`;
  return version ?? hash ?? deploy.id ?? "";
}

/** A deploy whose build the journal never confirmed: no `bundle_hash` and no
 * `commit` reached the record (the older writer of WID-036), so there is no
 * build identity to caption the capsule with. One predicate for the whole
 * Timeline — the environment lane paints such a capsule in the "build
 * unconfirmed" colour (capsuleColors.ts) and the legend explains exactly that
 * notation (legendKeys.ts), so the colour on screen and the legend entry can
 * never disagree about which deploys are unconfirmed. */
export function isDeployBuildUnconfirmed(deploy: { buildHash?: string | null }): boolean {
  return !deploy.buildHash;
}

function parseTime(value: string | null | undefined): number | undefined {
  if (!value) return undefined;
  const ms = Date.parse(value);
  return Number.isNaN(ms) ? undefined : ms;
}

/** One `deployment/recorded` event → one environment-lane capsule, or `null`
 * for a record that is not a deploy or carries no parsable time. */
export function deployCapsuleFromRecorded(
  record: DeploymentRecordedRecord,
  index = 0,
): TimelineDeployCapsule | null {
  if (record.kind !== DEPLOYMENT_RECORDED_KIND) return null;
  const payload = record.payload ?? {};

  const end = parseTime(payload.deployed_at) ?? parseTime(record.ts);
  if (end === undefined) return null;
  // A build that (per the journal) finished after its own deploy went live
  // would give a backwards capsule; clamp instead, so the capsule degenerates
  // to the deploy moment rather than being drawn right-to-left.
  const built = parseTime(payload.built_at);
  const start = built !== undefined ? Math.min(built, end) : end;

  // The caption itself is composed by the widget (`deployCapsuleLabel`), from
  // exactly these two fields — the resolver's job ends at the raw values.
  const buildHash = payload.bundle_hash ?? payload.commit ?? undefined;

  return {
    id: payload.deployment_id || `${DEPLOYMENT_RECORDED_KIND}:${record.ts}:${index}`,
    environment: payload.environment || UNKNOWN_ENVIRONMENT,
    start,
    end,
    version: payload.version?.trim() || "",
    buildHash: buildHash ?? undefined,
  };
}

/** Every deploy in a journal slice, in the order the events came, ready for
 * `TimelineCapsules`' `deploys` prop. Non-deploy and unplaceable records are
 * skipped — the environment lanes are not the "No time" bucket. */
export function deployCapsulesFromJournal(
  records: readonly DeploymentRecordedRecord[],
): TimelineDeployCapsule[] {
  return records
    .map((record, index) => deployCapsuleFromRecorded(record, index))
    .filter((capsule): capsule is TimelineDeployCapsule => capsule !== null);
}
