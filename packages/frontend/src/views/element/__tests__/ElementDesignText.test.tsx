import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { Panel, attributeRows, criterionLine, linkGroups, taskLine } from "../ElementDesignText";

/** @implements CON-093 */
describe("element card empty section", () => {
  it("element card empty section: renders one catalog line, never a lone dash or count 0", () => {
    const html = renderToStaticMarkup(<Panel testid="p" title="Attributes" count={0} empty="No attributes" />);
    expect(html).toContain("No attributes");
    expect(html).not.toContain("count");
    expect(html).not.toMatch(/>\s*[—-]\s*</);
  });

  it("element card empty section: a list section shows title, count badge and children", () => {
    const html = renderToStaticMarkup(
      <Panel testid="p" title="Links" count={2} empty="No links"><ul /></Panel>,
    );
    expect(html).toContain("Links");
    expect(html).toContain(">2<");
    expect(html).not.toContain("No links");
  });
});

/** @implements CON-095 */
describe("element card attributes and links", () => {
  it("lists own scalar attributes, kernel keys first, without acceptance or nested objects", () => {
    const rows = attributeRows({ custom: "x", acceptance: [{ id: "AC-1" }], trace: "info", estimate: { size: "S" } }, ["trace"]);
    expect(rows).toEqual([["trace", "info"], ["custom", "x"]]);
  });

  it("groups links by relationship type, parent and children first, empty groups dropped", () => {
    const groups = linkGroups({
      derived_from: ["SRC-BUG-397"],
      parent: "MOD-003",
      children: ["COM-2"],
      relationships: { implements: [{ target: "REQ-1" }], tested_by: [] },
    });
    expect(groups).toEqual([["parent", ["MOD-003"]], ["children", ["COM-2"]], ["derived_from", ["SRC-BUG-397"]], ["implements", ["REQ-1"]]]);
  });
});

/** @implements CON-096 */
describe("element card acceptance and task rows", () => {
  it("shows a criterion as its one-line expectation, else what it runs", () => {
    expect(criterionLine({ id: "AC-1", expected: "Run exits 0\nsecond line", command: "pytest" })).toBe("Run exits 0");
    expect(criterionLine({ id: "AC-2", command: "pytest -q" })).toBe("pytest -q");
  });

  it("shows a task as the first line of its goal, else its role, never its queue id", () => {
    expect(taskLine({ task_id: "PLAN-1::T1", status: "done", goal: "Fix the card\nmore" })).toBe("Fix the card");
    expect(taskLine({ task_id: "devops-5a46eede0eac", status: "done", role: "devops" })).toBe("devops");
  });
});
