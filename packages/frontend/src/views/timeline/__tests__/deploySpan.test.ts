/**
 * @implements WID-038
 *
 * Deploy time resolution for the environment lanes: a `deployment/recorded`
 * event becomes a capsule that spans build → live, keyed by the environment it
 * went to, captioned with version and shortened build hash. Payloads here are
 * copied from real journal records (`journal/2026-09.jsonl`), including the
 * ones whose `version` is null and the ones with no `built_at` at all.
 */
import { describe, expect, it } from "vitest";
import {
  deployCapsuleFromRecorded,
  deployCapsuleLabel,
  deployCapsulesFromJournal,
  isDeployBuildUnconfirmed,
  shortBuildHash,
  type DeploymentRecordedRecord,
} from "../deploySpan";

function recorded(payload: Record<string, unknown>, ts = "2026-09-20T18:00:58.315Z"): DeploymentRecordedRecord {
  return { kind: "deployment/recorded", ts, payload };
}

describe("deployCapsuleFromRecorded", () => {
  it("spans the capsule from build time to deploy time", () => {
    const capsule = deployCapsuleFromRecorded(
      recorded({
        deployment_id: "DEP-003",
        environment: "ENV-local",
        version: "1.4.0-dev",
        bundle_hash: "a6d2e938b2671988b4e081d75ad5e811726dc831",
        built_at: "2026-09-20T17:58:58Z",
        deployed_at: "2026-09-20T18:00:58Z",
      }),
    );

    expect(capsule).not.toBeNull();
    expect(capsule!.id).toBe("DEP-003");
    expect(capsule!.environment).toBe("ENV-local");
    expect(capsule!.start).toBe(Date.parse("2026-09-20T17:58:58Z"));
    expect(capsule!.end).toBe(Date.parse("2026-09-20T18:00:58Z"));
    // A duration, not a point.
    expect(capsule!.end - capsule!.start).toBe(2 * 60 * 1000);
  });

  it("falls back to the event's own ts when the payload has no deployed_at", () => {
    const capsule = deployCapsuleFromRecorded(
      recorded({ deployment_id: "DEP-009", environment: "ENV-local", commit: "bd03074" }),
    );

    expect(capsule!.start).toBe(Date.parse("2026-09-20T18:00:58.315Z"));
    expect(capsule!.end).toBe(capsule!.start);
  });

  it("collapses a record with no confirmed build to the deploy moment", () => {
    const capsule = deployCapsuleFromRecorded(
      recorded({
        deployment_id: "DEP-004",
        environment: "ENV-local",
        version: null,
        commit: "bd03074",
        deployed_at: "2026-09-21T05:33:26Z",
      }),
    );

    expect(capsule!.start).toBe(capsule!.end);
    expect(capsule!.version).toBe("");
    expect(capsule!.buildHash).toBe("bd03074");
  });

  it("clamps a build recorded after its own deploy instead of drawing backwards", () => {
    const capsule = deployCapsuleFromRecorded(
      recorded({
        deployment_id: "DEP-010",
        environment: "ENV-stage",
        built_at: "2026-09-21T06:00:00Z",
        deployed_at: "2026-09-21T05:33:26Z",
      }),
    );

    expect(capsule!.start).toBe(capsule!.end);
    expect(capsule!.end - capsule!.start).toBe(0);
  });

  it("prefers the bundle hash over the commit for the caption", () => {
    const capsule = deployCapsuleFromRecorded(
      recorded({ deployment_id: "DEP-011", environment: "ENV-local", commit: "bd03074", bundle_hash: "a6d2e93" }),
    );

    expect(capsule!.buildHash).toBe("a6d2e93");
  });

  it("ignores records that are not deploys and ones with no parsable time", () => {
    expect(deployCapsuleFromRecorded({ kind: "incident/updated", ts: "2026-09-21T05:33:26Z" })).toBeNull();
    expect(deployCapsuleFromRecorded({ kind: "deployment/recorded", ts: "not-a-date" })).toBeNull();
  });

  it("keeps a deploy with no environment on a lane of its own rather than dropping it", () => {
    const capsule = deployCapsuleFromRecorded(recorded({ deployment_id: "DEP-012", environment: null }));
    expect(capsule!.environment).toBe("unknown");
  });
});

describe("deployCapsulesFromJournal", () => {
  it("keeps the deploys of a mixed journal slice, in order, and skips the rest", () => {
    const capsules = deployCapsulesFromJournal([
      recorded({ deployment_id: "DEP-003", environment: "ENV-local", deployed_at: "2026-09-20T18:00:58Z" }),
      { kind: "incident/updated", ts: "2026-09-20T19:00:00Z" },
      recorded({ deployment_id: "DEP-004", environment: "ENV-stage", deployed_at: "2026-09-21T05:33:26Z" }),
    ]);

    expect(capsules.map((c) => c.id)).toEqual(["DEP-003", "DEP-004"]);
    // Two environments in the slice → two lane keys for the widget to split on.
    expect(capsules.map((c) => c.environment)).toEqual(["ENV-local", "ENV-stage"]);
  });

  it("gives a record without a deployment id a stable id of its own", () => {
    const capsules = deployCapsulesFromJournal([
      recorded({ environment: "ENV-local" }),
      recorded({ environment: "ENV-local" }),
    ]);

    expect(new Set(capsules.map((c) => c.id)).size).toBe(2);
  });
});

describe("deployCapsuleLabel", () => {
  it("shortens a full build hash next to the version", () => {
    expect(
      deployCapsuleLabel({ version: "1.4.0", buildHash: "a6d2e938b2671988b4e081d75ad5e811726dc831" }),
    ).toBe("1.4.0 (a6d2e93)");
  });

  it("captions a versionless deploy with its short hash alone", () => {
    expect(deployCapsuleLabel({ id: "DEP-004", version: null, buildHash: "bd030748899" })).toBe("bd03074");
  });

  it("falls back to the version alone when the build is unconfirmed", () => {
    expect(deployCapsuleLabel({ version: "1.4.0" })).toBe("1.4.0");
  });

  it("never returns an empty caption for a deploy that has an id", () => {
    expect(deployCapsuleLabel({ id: "DEP-013", version: "  ", buildHash: null })).toBe("DEP-013");
  });

  it("leaves an already-short hash alone", () => {
    expect(shortBuildHash("bd03074")).toBe("bd03074");
    expect(shortBuildHash(null)).toBeUndefined();
  });
});

describe("isDeployBuildUnconfirmed", () => {
  it("is true exactly when no build hash reached the record", () => {
    // A record of the newer writer carries `bundle_hash`; the older one
    // carried neither it nor a commit.
    expect(
      isDeployBuildUnconfirmed(
        deployCapsuleFromRecorded(
          recorded({ deployment_id: "DEP-013", bundle_hash: "a5fd5d9", built_at: "2026-09-26T20:03:07Z" }),
        )!,
      ),
    ).toBe(false);
    expect(
      isDeployBuildUnconfirmed(deployCapsuleFromRecorded(recorded({ deployment_id: "DEP-003" }))!),
    ).toBe(true);
  });
});
