/**
 * @implements COM-177
 *
 * The shared pending-owner-item actions module: which actions each kind
 * allows (WID-045's table), that every handler makes exactly ONE client
 * call, and that an action nobody registered a call for fails loudly
 * instead of silently doing nothing.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { McpClient } from "@/mcp/McpClient";
import {
  OWNER_INBOX_ACTION_HANDLERS,
  allowedOwnerInboxActions,
  answerOwnerInboxItem,
  approveOwnerInboxItem,
  isOwnerInboxActionAvailable,
  refineOwnerInboxItem,
  registerOwnerInboxActionCall,
  rejectOwnerInboxItem,
  retryOwnerInboxItem,
} from "../ownerInboxActions";

const callToolJson = vi.fn();
const mcp = { callToolJson } as unknown as McpClient;

beforeEach(() => {
  callToolJson.mockReset();
  callToolJson.mockResolvedValue({ status: "ok" });
});

describe("allowedOwnerInboxActions (COM-176's kind decides, not the caller)", () => {
  it("maps every kind to its actions", () => {
    expect(allowedOwnerInboxActions("gate")).toEqual(["approve", "reject"]);
    expect(allowedOwnerInboxActions("question")).toEqual(["answer"]);
    expect(allowedOwnerInboxActions("failed")).toEqual(["retry"]);
    expect(allowedOwnerInboxActions("blocked")).toEqual(["refine"]);
    expect(allowedOwnerInboxActions("answered_closed")).toEqual([]);
  });
});

describe("the five handlers", () => {
  it("answers the question item itself with one call", async () => {
    await answerOwnerInboxItem(mcp, { id: "Q-7", kind: "question" }, "go ahead");

    expect(callToolJson).toHaveBeenCalledTimes(1);
    expect(callToolJson).toHaveBeenCalledWith("answer_question", { question_id: "Q-7", answer: "go ahead" });
  });

  it("retries/refines by answering the escalation question the item carries", async () => {
    await retryOwnerInboxItem(mcp, { id: "failed:PLAN-1", kind: "failed", payload: { question_id: "Q-9" } });
    expect(callToolJson).toHaveBeenLastCalledWith("answer_question", { question_id: "Q-9", answer: "retry" });

    await refineOwnerInboxItem(mcp, { id: "blocked:REQ-1", kind: "blocked", payload: { question_id: "Q-9" } });
    expect(callToolJson).toHaveBeenLastCalledWith("answer_question", { question_id: "Q-9", answer: "refine" });

    expect(callToolJson).toHaveBeenCalledTimes(2);
  });

  it("rejects an action no bundle registered a client call for, without calling anything", async () => {
    expect(isOwnerInboxActionAvailable("approve")).toBe(false);
    await expect(approveOwnerInboxItem(mcp, { id: "g-1", kind: "gate" })).rejects.toThrow(/Approve/);
    expect(callToolJson).not.toHaveBeenCalled();
  });

  it("uses a registered call — one call, the registered tool — for both entry points", async () => {
    registerOwnerInboxActionCall("reject", {
      tool: "decide",
      args: (target) => ({ element_id: target.payload?.element_id, decision: "rejected" }),
    });

    expect(isOwnerInboxActionAvailable("reject")).toBe(true);
    await rejectOwnerInboxItem(mcp, { id: "g-1", kind: "gate", payload: { element_id: "REQ-1" } });
    expect(callToolJson).toHaveBeenCalledTimes(1);
    expect(callToolJson).toHaveBeenCalledWith("decide", { element_id: "REQ-1", decision: "rejected" });

    // The handler table (what an Inbox row renders from) is the same code.
    await OWNER_INBOX_ACTION_HANDLERS.reject(mcp, { id: "g-1", kind: "gate", payload: { element_id: "REQ-1" } }, "");
    expect(callToolJson).toHaveBeenCalledTimes(2);
  });
});
