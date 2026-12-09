import { describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { createElement } from "react";
import { ReplayRunsGroup } from "../ReplayRunsGroup";
import { mapReplayRunRow } from "../replayRunRows";

const row = mapReplayRunRow({
  run_id: "r1",
  candidate_ref: "soul@c1",
  benchmark_set_id: "bs1",
  task_refs: ["t1", "t2"],
  launch_source: "auto",
  verdict: "rejected_early",
});

describe("ReplayRunsGroup", () => {
  it("renders the explicit empty state for no rows", () => {
    const html = renderToStaticMarkup(
      createElement(ReplayRunsGroup, { rows: [], onOpenJournal: vi.fn() }),
    );
    expect(html).toContain("replay-runs-empty");
  });
  it("renders row fields and 'no data' for unknown cost", () => {
    const html = renderToStaticMarkup(
      createElement(ReplayRunsGroup, { rows: [row], onOpenJournal: vi.fn() }),
    );
    for (const t of ["soul@c1", "bs1", "auto", "rejected_early", "no data", "Journal events"]) {
      expect(html).toContain(t);
    }
  });
});
