// @vitest-environment jsdom
/** @implements COM-176 */
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import { allowedOwnerInboxActions } from "../ownerInboxActions";
import {
  classifyOwnerInboxItems,
  countOwnerInboxItems,
  isListedInOwnerInbox,
  resetOwnerInboxSnapshot,
  selectInboxStreams,
  useOwnerInboxItems,
  type OwnerInboxItemsResult,
  type OwnerInboxSourceItem,
} from "../ownerInboxSelector";

const { callToolJson } = vi.hoisted(() => ({ callToolJson: vi.fn() }));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => ({ callToolJson }) }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => {} }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const item = (id: string, over: Partial<OwnerInboxSourceItem> = {}): OwnerInboxSourceItem => ({
  id,
  kind: "question",
  title: id,
  text: id,
  status: "open",
  ...over,
});

describe("ownerInboxSelector", () => {
  it("activeCount owner audience: answered, obsolete and a team gate question stay out", () => {
    const r = countOwnerInboxItems([
      item("q1", { audience: "owner" }),
      item("q2", { audience: "owner" }),
      item("q3", { audience: "owner" }),
      item("a1", { kind: "answered_closed", status: "answered", audience: "owner" }),
      item("a2", { kind: "answered_closed", status: "answered", audience: "owner" }),
      item("o1", { obsolete: true, audience: "owner" }),
      item("g1", { kind: "gate", status: "pending", audience: "team" }),
    ]);
    expect(r.activeCount).toBe(3);
    expect(r.teamCount).toBe(1);
    expect(r.items.find((i) => i.id === "g1")?.active).toBe(false);
  });

  it("no count while feed pending: undefined before the feed answers, then the feed's counts", async () => {
    resetOwnerInboxSnapshot();
    let answer: (value: unknown) => void = () => {};
    callToolJson.mockReset();
    callToolJson.mockImplementation((tool: string) => {
      if (tool !== "inbox") throw new Error(`unexpected tool ${tool}`);
      return new Promise((resolve) => {
        answer = resolve;
      });
    });
    let selector: OwnerInboxItemsResult | undefined;
    const Probe = () => {
      selector = useOwnerInboxItems();
      return null;
    };
    const container = document.createElement("div");
    const root = createRoot(container);
    await act(async () => root.render(createElement(Probe)));

    expect(selector?.pending).toBe(true);
    expect(selector?.activeCount).toBeUndefined();
    expect(selector?.teamCount).toBeUndefined();

    await act(async () => {
      answer({ open_count: 5, open_count_owner: 2, open_count_team: 3, questions: [] });
      for (let i = 0; i < 10; i++) await Promise.resolve();
    });
    expect(selector?.pending).toBe(false);
    expect(selector?.activeCount).toBe(2);
    expect(selector?.teamCount).toBe(3);
    act(() => root.unmount());
    resetOwnerInboxSnapshot();
  });

  it("activeCount counts owner questions only; team questions and gates are teamCount", () => {
    const items = [
      item("q1"),
      item("t1", { audience: "team" }),
      item("q2"),
      item("q3"),
      item("a1", { kind: "answered_closed", status: "answered" }),
      item("a2", { kind: "answered_closed", status: "answered" }),
      item("o1", { obsolete: true }),
      item("g1", { kind: "gate" }),
    ];
    const r = countOwnerInboxItems(items);
    expect(r.activeCount).toBe(3);
    expect(r.teamCount).toBe(2);
    expect(r.items.filter((i) => i.active)).toHaveLength(r.activeCount);
  });

  it("team audience: team questions and gates are inactive and only raise teamCount", () => {
    const r = countOwnerInboxItems([
      item("q1"),
      item("t1", { audience: "team" }),
      item("t2", { audience: "team" }),
      item("g1", { kind: "gate", audience: "team" }),
    ]);
    expect(r.activeCount).toBe(1);
    expect(r.teamCount).toBe(3);
    expect(r.items.filter((i) => i.audience === "team").every((i) => !i.active)).toBe(true);
  });

  it("audience from feed: a team item titled like a product question stays inactive", () => {
    const r = countOwnerInboxItems([
      item("q1", { audience: "owner" }),
      item("t1", { audience: "team", title: "Which pricing plan should we ship?" }),
      item("t2", { audience: "team" }),
    ]);
    expect(r.items.find((i) => i.id === "t1")?.active).toBe(false);
    expect(r.activeCount).toBe(1);
    expect(r.teamCount).toBe(2);
  });

  /** @implements COM-176 — AC-19 */
  it("team audience never listed: an open technical team question is not active, only teamCount", () => {
    const r = countOwnerInboxItems([
      item("q1", { audience: "owner", title: "Approve the release scope?" }),
      item("t1", { audience: "team", title: "Which retry policy should the worker use?" }),
    ]);
    expect(r.activeCount).toBe(1);
    expect(r.teamCount).toBe(1);
    expect(r.items.find((i) => i.id === "t1")?.active).toBe(false);
    expect(r.items.filter((i) => i.active).map((i) => i.id)).toEqual(["q1"]);
    expect(r.items.filter(isListedInOwnerInbox).map((i) => i.id)).toEqual(["q1"]);
  });

  it("activeCount equals active rows and items keep source order", () => {
    const r = countOwnerInboxItems([item("b"), item("a", { obsolete: true }), item("c", { kind: "failed" })]);
    expect(r.items.map((i) => i.id)).toEqual(["b", "a", "c"]);
    expect(r.items.map((i) => i.kind)).toEqual(["question", "answered_closed", "failed"]);
    expect(r.activeCount).toBe(1);
  });

  it("failed inactive: confirmed element, superseded plan or later success", () => {
    const r = classifyOwnerInboxItems([
      item("f1", { kind: "failed", planElementStatuses: ["confirmed"] }),
      item("f2", { kind: "failed", planNotCurrent: true }),
      item("f3", { kind: "failed", laterSuccess: true }),
    ]);
    expect(r.map((i) => i.active)).toEqual([false, false, false]);
    expect(r.map((i) => i.kind)).toEqual(["answered_closed", "answered_closed", "answered_closed"]);
  });

  it("blocked of a dead plan is closed, blocked of a live plan counts", () => {
    const r = countOwnerInboxItems([
      item("b1", { kind: "blocked", planNotCurrent: true }),
      item("b2", { kind: "blocked" }),
    ]);
    expect(r.items.map((i) => i.kind)).toEqual(["answered_closed", "blocked"]);
    expect(r.activeCount).toBe(0);
  });

  it("failed live plan stays a failed row but is not active (Ops screen)", () => {
    const r = countOwnerInboxItems([item("f1", { kind: "failed", planElementStatuses: ["draft"] })]);
    expect(r.activeCount).toBe(0);
    expect(r.items[0].kind).toBe("failed");
  });

  /** @implements WID-044 */
  it("WID-044: abandoned in_progress plans of confirmed elements are inactive, badge = owner questions only", () => {
    const dead = { planElementStatuses: ["confirmed"] };
    const items = [
      item("q1"),
      item("q2"),
      item("g1", { kind: "gate" }),
      item("b-live", { kind: "blocked", planElementStatuses: ["in_progress"] }),
      item("f-live", { kind: "failed", planElementStatuses: ["in_progress"] }),
      item("b-dead", { kind: "blocked", ...dead }),
      item("f-dead1", { kind: "failed", ...dead }),
      item("f-dead2", { kind: "failed", ...dead }),
    ];
    const r = countOwnerInboxItems(items);
    expect(r.activeCount).toBe(2);
    const byId = Object.fromEntries(r.items.map((i) => [i.id, i]));
    for (const id of ["b-dead", "f-dead1", "f-dead2"]) {
      expect(byId[id].active).toBe(false);
      expect(byId[id].kind).toBe("answered_closed");
      expect(allowedOwnerInboxActions(byId[id].kind)).not.toContain("retry");
    }
    expect(allowedOwnerInboxActions(byId["f-live"].kind)).toContain("retry");
  });

  it("WID-044: confirming a failed row's element removes the row from the active part and drops the badge", () => {
    const failed = item("f1", { kind: "failed", planElementStatuses: ["in_progress"] });
    const before = countOwnerInboxItems([item("q1"), failed]);
    expect(before.activeCount).toBe(1);
    const after = countOwnerInboxItems([item("q1"), { ...failed, planElementStatuses: ["confirmed"] }]);
    expect(after.activeCount).toBe(1);
    expect(after.items.filter((i) => i.active).map((i) => i.id)).toEqual(["q1"]);
    expect(after.items.find((i) => i.id === "f1")?.kind).toBe("answered_closed");
  });

  it("plan items handled by agents: failed and blocked stay out of the count, unhandled ones too", () => {
    const r = countOwnerInboxItems([
      item("f-fix", { kind: "failed", handled: true }),
      item("b-fix", { kind: "blocked", handled: true }),
      item("f-open", { kind: "failed", handled: false }),
    ]);
    expect(r.items.map((i) => i.active)).toEqual([false, false, false]);
    expect(r.activeCount).toBe(0);
  });

  /** @implements COM-176 — AC-14 */
  it("plan items handled by agents: projection fixture of superseded, FIX-1 and failed-without-remedy plans", () => {
    const projection = [
      item("plan-superseded", { kind: "failed", status: "failed", planNotCurrent: true }),
      item("plan-fix-1", { kind: "failed", status: "failed", planElementStatuses: ["in_progress"], handled: true }),
      item("plan-failed", { kind: "failed", status: "failed", planElementStatuses: ["in_progress"], handled: false }),
    ];
    const r = countOwnerInboxItems(projection);
    expect(r.activeCount).toBe(0);
    expect(r.items.filter((i) => i.active)).toEqual([]);
    expect(r.items.find((i) => i.id === "plan-superseded")).toMatchObject({ kind: "answered_closed", active: false });
    expect(r.items.find((i) => i.id === "plan-fix-1")).toMatchObject({ kind: "failed", active: false, handled: true });
  });

  /** @implements COM-176 — AC-16 */
  it("blocked items are never active, whoever is acting", () => {
    const r = countOwnerInboxItems([
      item("blocked:REQ-1", { kind: "blocked", status: "blocked", elementStatus: "in_progress", handled: false }),
      item("blocked:REQ-2", { kind: "blocked", status: "blocked", elementStatus: "in_progress", handled: true }),
    ]);
    expect(r.activeCount).toBe(0);
    expect(r.items.find((i) => i.id === "blocked:REQ-1")).toMatchObject({ kind: "blocked", active: false });
    expect(r.items.find((i) => i.id === "blocked:REQ-2")).toMatchObject({ kind: "blocked", active: false, handled: true });
  });

  it("confirmed or deprecated elements are not active; untriaged breakpoint is", () => {
    const r = classifyOwnerInboxItems([
      item("c1", { elementStatus: "confirmed" }),
      item("d1", { elementStatus: "deprecated" }),
      item("bp1", { kind: "blocked", sourceLabel: "breakpoint" }),
    ]);
    expect(r.map((i) => i.active)).toEqual([false, false, true]);
    expect(countOwnerInboxItems(r).activeCount).toBe(1);
  });

  /** @implements COM-176 — AC-18 */
  it("owner decisions only: failed, blocked, environment, release hold and team items are not active", () => {
    const r = countOwnerInboxItems([
      item("q1", { audience: "owner" }),
      item("q2", { audience: "owner" }),
      item("plan-failed", { kind: "failed", status: "failed", planElementStatuses: ["in_progress"] }),
      item("blocked:REQ-1", { kind: "blocked", status: "blocked", elementStatus: "in_progress" }),
      item("env", { audience: "team", rule: "environment_failure" }),
      item("hold", { kind: "gate", status: "pending", rule: "release_hold" }),
      item("esc", { audience: "team" }),
    ]);
    expect(r.activeCount).toBe(2);
    expect(r.items.filter((i) => i.active).map((i) => i.id)).toEqual(["q1", "q2"]);
  });

  /** @implements COM-3097 — AC-1 */
  it("decisions and incoming streams", async () => {
    resetOwnerInboxSnapshot();
    let resolveInbox: (value: unknown) => void = () => {};
    callToolJson.mockReset();
    callToolJson.mockImplementation((tool: string) => {
      if (tool !== "inbox") throw new Error(`unexpected tool ${tool}`);
      return new Promise((resolve) => {
        resolveInbox = resolve;
      });
    });

    let selector: OwnerInboxItemsResult | undefined;
    const Probe = () => {
      selector = useOwnerInboxItems();
      return null;
    };
    const container = document.createElement("div");
    const root = createRoot(container);
    await act(async () => root.render(createElement(Probe)));

    // Before the single inbox answer arrives, both stream counters are undefined.
    expect(selector?.pending).toBe(true);
    expect(selector?.decisionsCount).toBeUndefined();
    expect(selector?.incomingCount).toBeUndefined();
    expect(selector?.streams.decisions.count).toBeUndefined();
    expect(selector?.streams.incoming.count).toBeUndefined();

    await act(async () => {
      resolveInbox({
        open_count: 2,
        open_count_owner: 1,
        open_count_team: 1,
        questions: [
          {
            id: "q-owner",
            question: "Approve onboarding copy?",
            status: "open",
            audience: "owner",
            timestamp: "2026-10-14T10:00:00Z",
          },
          {
            id: "q-team",
            question: "Which retry backoff?",
            status: "open",
            audience: "team",
            timestamp: "2026-10-14T09:50:00Z",
          },
        ],
        incoming_count: 2,
        incoming: [
          {
            id: "SRC-401",
            channel: "email",
            sender: "customer@example.com",
            time: "2026-10-14T10:05:00Z",
            short_text: "Invoice PDF fails to export",
            attachments: [{ name: "trace.pdf", url: "/files/trace.pdf", content_type: "application/pdf" }],
            state: "new",
            looks_like: "SRC-112",
            related_sources: ["SRC-112"],
          },
          {
            id: "SRC-402",
            channel: "slack",
            sender: "@alice",
            time: "2026-10-14T10:04:00Z",
            short_text: "Alert from log detector on checkout",
            attachments: ["log.txt"],
            state: "new",
          },
          {
            id: "SRC-403",
            channel: "jira",
            sender: "bob",
            time: "2026-10-14T09:30:00Z",
            short_text: "Duplicate checkout ticket",
            state: "merged",
            merged_into: "SRC-402",
          },
          {
            id: "SRC-404",
            channel: "screen",
            sender: "owner",
            time: "2026-10-14T09:10:00Z",
            short_text: "Out-of-scope remark",
            state: "declined",
            decline_reason: "Out of scope for release",
          },
        ],
      });
      for (let i = 0; i < 10; i++) await Promise.resolve();
    });

    // One-door rule: exactly one inbox call, no second queue or polling call.
    expect(callToolJson).toHaveBeenCalledTimes(1);
    expect(callToolJson).toHaveBeenCalledWith("inbox", expect.any(Object));

    expect(selector?.pending).toBe(false);
    expect(selector?.decisionsCount).toBe(1);
    expect(selector?.activeCount).toBe(1);
    expect(selector?.decisions.map((d) => d.id)).toEqual(["q-owner"]);
    expect(selector?.streams.decisions.count).toBe(1);
    expect(selector?.streams.decisions.items.map((d) => d.id)).toEqual(["q-owner"]);

    expect(selector?.incomingCount).toBe(2);
    expect(selector?.streams.incoming.count).toBe(2);
    expect(selector?.incoming.map((s) => s.id)).toEqual(["SRC-401", "SRC-402", "SRC-403", "SRC-404"]);
    expect(selector?.incoming[0]).toMatchObject({
      id: "SRC-401",
      channel: "email",
      sender: "customer@example.com",
      time: "2026-10-14T10:05:00Z",
      shortText: "Invoice PDF fails to export",
      attachments: [{ name: "trace.pdf", url: "/files/trace.pdf", contentType: "application/pdf" }],
      state: "new",
      looksLike: "SRC-112",
      relatedSources: ["SRC-112"],
      active: true,
    });
    expect(selector?.incoming[1].attachments).toEqual([{ name: "log.txt" }]);
    expect(selector?.incoming[2]).toMatchObject({ state: "merged", mergedInto: "SRC-402", active: false });
    expect(selector?.incoming[3]).toMatchObject({
      state: "declined",
      declineReason: "Out of scope for release",
      active: false,
    });

    // Pure selectInboxStreams fallback when server omits incoming_count.
    const derived = selectInboxStreams({
      decisionsItems: classifyOwnerInboxItems([item("q1", { audience: "owner" })]),
      decisionsCount: 1,
      incomingItems: selector!.incoming,
      incomingCount: undefined,
      loaded: true,
    });
    expect(derived.decisions.count).toBe(1);
    expect(derived.incoming.count).toBe(2);

    act(() => root.unmount());
    resetOwnerInboxSnapshot();
  });
});
