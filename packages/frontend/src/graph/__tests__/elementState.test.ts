/** @implements CON-160 @implements CON-161 */
import { expect, it } from "vitest";
import { activeCountLabel, countLabel } from "../countLabel";
import { selectElementState } from "../elementState";

it("never shows confirmed together with verifying or release done with verify running", () => {
  const confirmed = selectElementState({ status: "confirmed", verify: "running", release: "pending" });
  expect(confirmed).toMatchObject({ stage: "done", verify: "passed", release: "done" });
  const draft = selectElementState({ status: "draft", verify: "running", release: "done" });
  expect(draft.release).toBe("pending");
  expect(draft.label).toBe("draft · verify running · release pending");
});

it("labels counts with what they count and over which set", () => {
  expect(countLabel(12, "active", 40)).toBe("12 active of 40 total");
  const els = [{ status: "draft" }, { status: "deprecated" }] as never[];
  expect(activeCountLabel(els, "sources")).toBe("1 active of 2 total sources");
});
