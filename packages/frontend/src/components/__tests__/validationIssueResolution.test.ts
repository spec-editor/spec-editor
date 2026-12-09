/**
 * WID-059: a validation row's element id resolves against the current model
 * before the UI decides whether to render it as a link.
 */
import { describe, expect, it } from "vitest";
import {
  resolveValidationIssueElementIds,
  type ValidationIssueLike,
} from "../validationIssueResolution";

describe("resolveValidationIssueElementIds", () => {
  const known = new Set(["REQ-001", "REQ-002"]);

  it("marks an existing id resolvable and returns it", () => {
    const issues: ValidationIssueLike[] = [
      { element_id: "REQ-001", message: "missing acceptance criteria" },
    ];

    const [resolved] = resolveValidationIssueElementIds(issues, known);

    expect(resolved.elementId).toBe("REQ-001");
    expect(resolved.resolvable).toBe(true);
    expect(resolved.issue).toBe(issues[0]);
  });

  it("marks an id absent from the model as not resolvable", () => {
    const issues: ValidationIssueLike[] = [
      { element_id: "REQ-999", message: "dangling reference" },
    ];

    const [resolved] = resolveValidationIssueElementIds(issues, known);

    expect(resolved.elementId).toBe("REQ-999");
    expect(resolved.resolvable).toBe(false);
  });

  it("marks a message with no element id as not resolvable", () => {
    const issues: ValidationIssueLike[] = [
      { message: "project-wide inconsistency, no single element" },
    ];

    const [resolved] = resolveValidationIssueElementIds(issues, known);

    expect(resolved.elementId).toBeNull();
    expect(resolved.resolvable).toBe(false);
  });

  it("treats an empty-string element id the same as no id", () => {
    const issues: ValidationIssueLike[] = [{ element_id: "" }];

    const [resolved] = resolveValidationIssueElementIds(issues, known);

    expect(resolved.elementId).toBeNull();
    expect(resolved.resolvable).toBe(false);
  });

  it("accepts a plain iterable, not just a Set, for known ids", () => {
    const issues: ValidationIssueLike[] = [{ element_id: "REQ-002" }];

    const [resolved] = resolveValidationIssueElementIds(issues, ["REQ-002"]);

    expect(resolved.resolvable).toBe(true);
  });
});
