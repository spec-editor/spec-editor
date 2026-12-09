/**
 * Single element-state selector (CON-160): the status, delivery stage, release
 * and verify progress of an element, read by the card, the Delivery strip, the
 * tree, the trace map and the dashboards instead of each keeping its own copy.
 * The result is always consistent: a settled element (confirmed or deprecated)
 * is never verifying, and release is done only after verify has passed.
 * Pure, no React.
 *
 * @implements CON-160
 */
import type { DeliveryStage } from "./openDefects";

export type ReleaseProgress = "none" | "pending" | "done";
export type VerifyProgress = "none" | "running" | "passed" | "failed";

export interface ElementStateInput {
  status: string;
  /** Delivery stage reported for the element, if it is in delivery. */
  stage?: DeliveryStage | null;
  release?: ReleaseProgress | null;
  verify?: VerifyProgress | null;
}

export interface ElementState {
  status: string;
  stage: DeliveryStage | "done" | null;
  release: ReleaseProgress;
  verify: VerifyProgress;
  /** One-line text every screen shows for this state. */
  label: string;
}

const SETTLED = new Set(["confirmed", "deprecated"]);

export function selectElementState(input: ElementStateInput): ElementState {
  const settled = SETTLED.has(input.status);
  let verify: VerifyProgress = input.verify ?? "none";
  let release: ReleaseProgress = input.release ?? "none";
  let stage: ElementState["stage"] = input.stage ?? null;
  if (settled) {
    // Confirmed work is delivered: nothing is still verifying or awaiting release.
    if (input.status === "confirmed") {
      stage = "done";
      if (verify === "running") verify = "passed";
      if (release === "pending") release = "done";
    } else {
      stage = null;
      verify = "none";
      release = "none";
    }
  } else {
    // Release cannot be done while verify has not passed.
    if (release === "done" && verify !== "passed") release = "pending";
  }
  const parts = [input.status];
  if (stage) parts.push(stage);
  if (verify !== "none") parts.push(`verify ${verify}`);
  if (release !== "none") parts.push(`release ${release}`);
  return { status: input.status, stage, release, verify, label: parts.join(" · ") };
}
