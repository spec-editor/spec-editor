/** @implements REQ-393 — real MCP deltas, retained UI state and no full tree polls. */
import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openView, readPorts, step } from "./helpers.js";
import type { McpClient } from "../../frontend/src/mcp/McpClient";

type PollWindow = Window & {
  __specEditor: any;
  __pollDeltaClient: McpClient;
};

async function captureClient(page: Page): Promise<void> {
  // Use the public plugin API to access the actual page's shared client.
  await page.evaluate(() => {
    const win = window as PollWindow;
    const shell = win.__specEditor;
    shell.api.registerHeaderAction(function PollProbe() {
      const client = shell.hooks.useMcp();
      shell.React.useEffect(() => { win.__pollDeltaClient = client; }, [client]);
      return null;
    });
  });
  await page.waitForFunction(() => Boolean((window as PollWindow).__pollDeltaClient));
}

interface WireRead {
  tool: string;
  args: Record<string, unknown>;
  answer: Record<string, any>;
  bytes: number;
}

const TREE_READS = new Set(["tree", "list_all_elements"]);

/** Records polled reads; tree reads sent without `poll` (full reloads) go to `unpolled`. */
async function observePolls(page: Page, unpolled: string[] = []): Promise<WireRead[]> {
  const reads: WireRead[] = [];
  await page.route("**/mcp", async (route) => {
    const post = route.request().postDataJSON();
    if (!post?.params?.arguments?.poll) {
      if (TREE_READS.has(post?.params?.name)) unpolled.push(post.params.name);
      return route.continue();
    }
    const response = await route.fetch();
    const body = await response.text();
    const envelope = JSON.parse(body);
    expect(envelope.error, body).toBeUndefined();
    expect(envelope.result.isError, body).not.toBe(true);
    reads.push({ tool: post.params.name, args: post.params.arguments,
      answer: JSON.parse(envelope.result.content[0].text), bytes: Buffer.byteLength(body) });
    await route.fulfill({ response, body });
  });
  return reads;
}

test("unchanged polls are empty and small and retain the visible tree @poll-delta", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
  const unpolled: string[] = [];
  const reads = await observePolls(page, unpolled);
  await openView(page, "diagram");
  await captureClient(page);
  const tree = page.locator('[data-spec-id="WID-014"]');
  await expect(tree.locator(".aspect-count").first()).toBeVisible();
  // A warm-up step that moves on is a real change of pipeline_status: "unchanged" starts after warm-up.
  const { mcpPort } = readPorts();
  await expect.poll(async () => JSON.parse(await mcpCallTool(mcpPort, "pipeline_status", {})).lifecycle?.state,
    { timeout: 60_000, message: "pipeline warm-up finished" }).not.toBe("starting");
  const before = await tree.innerText();
  const first = await page.evaluate(async () => {
    const client = (window as PollWindow).__pollDeltaClient;
    return Promise.all([
      client.callToolJson("pipeline_status", {}),
      client.callToolJson("projection_get", { key: "delivery_state" }),
      client.callToolJson("tree", {}),
      client.callToolJson("list_all_elements", { fields: "tree" }),
    ]);
  });
  for (const answer of first) expect(answer).not.toHaveProperty("error");
  const start = reads.length;
  const unpolledStart = unpolled.length;
  for (let poll = 0; poll < 2; poll++) {
    const received = await page.evaluate(async () => {
      const win = window as PollWindow;
      const client = win.__pollDeltaClient;
      const answers = await Promise.all([
        client.callToolJson("pipeline_status", {}),
        client.callToolJson("projection_get", { key: "delivery_state" }),
        client.callToolJson("tree", {}),
        client.callToolJson("list_all_elements", { fields: "tree" }),
      ]);
      await win.__specEditor.mcp.reloadElementTree(client);
      return answers;
    });
    expect(received).toEqual(first);
  }
  const polls = reads.slice(start);
  expect(polls.length).toBeGreaterThanOrEqual(8);
  expect(new Set(polls.map((poll) => poll.tool))).toEqual(
    new Set(["pipeline_status", "projection_get", "tree", "list_all_elements"]));
  for (const poll of polls) {
    expect(poll.args.poll_cursor, poll.tool).toEqual(expect.any(String));
    expect(poll.answer, poll.tool).toEqual({});
    expect(poll.bytes, poll.tool).toBeLessThan(256);
  }
  // The tree is not reloaded: no tree read bypassed the poll in this window.
  expect(unpolled.slice(unpolledStart), "full tree reads without a poll cursor").toEqual([]);
  expect(await tree.innerText()).toBe(before);
  expect(errors).toEqual([]);
  await step(page, null, "poll-delta-unchanged-tree");
});

test("tree polls apply edits and deletions and preserve each client's cursor @poll-delta @mcp-write-delete", async ({ page }) => {
  const { mcpPort } = readPorts();
  const id = "SRC-BUG-39301";
  const created = JSON.parse(await mcpCallTool(mcpPort, "write_element", {
    intent: "create", id, aspect: "sources", element_type: "source", status: "draft",
    title: "Poll delta before", content: "Isolated delta polling fixture.",
  }));
  expect(created.status).toBe("ok");
  const reads = await observePolls(page);
  await openView(page, "diagram");
  await captureClient(page);
  await page.locator('[data-spec-id="WID-014"] .tree-search input').fill(id);
  await expect(page.locator(`[data-element-id="${id}"]`)).toBeVisible();
  await page.evaluate(async () => {
    await (window as PollWindow).__pollDeltaClient.callToolJson("tree", { aspect: "sources" });
  });
  const initial = JSON.parse(await mcpCallTool(mcpPort, "tree", { poll: true, aspect: "sources" }));
  expect(initial.poll_cursor).toEqual(expect.any(String));

  const start = reads.length;
  const edited = JSON.parse(await mcpCallTool(mcpPort, "write_element", {
    intent: "update", id, title: "Poll delta after",
  }));
  expect(edited.status).toBe("ok");
  const changed = await page.evaluate(async () => {
    const client = (window as PollWindow).__pollDeltaClient;
    return Promise.all([
      client.callToolJson("tree", { aspect: "sources" }),
      client.callToolJson("list_all_elements", { fields: "tree" }),
    ]);
  });
  for (const answer of changed) {
    expect(JSON.stringify(answer)).toContain("Poll delta after");
    expect(JSON.stringify(answer)).not.toContain("Poll delta before");
  }
  await expect(page.locator(`[data-element-id="${id}"]`)).toContainText("Poll delta after");
  const editPolls = reads.slice(start).filter((poll) => poll.tool === "tree" || poll.tool === "list_all_elements");
  expect(editPolls.some((poll) => poll.answer.changes?.some((change: any) => change.value === "Poll delta after"))).toBe(true);
  for (const poll of editPolls) {
    expect(poll.args.poll_cursor).toEqual(expect.any(String));
    expect(poll.answer).not.toHaveProperty("elements");
    expect(poll.answer).not.toHaveProperty("aspects");
  }
  // Another client still holding the earlier answer receives the same edit.
  const delta = JSON.parse(await mcpCallTool(mcpPort, "tree", {
    poll: true, aspect: "sources", poll_cursor: initial.poll_cursor,
  }));
  expect(delta.changes).toEqual([{ path: expect.any(Array), value: "Poll delta after" }]);
  expect(JSON.parse(await mcpCallTool(mcpPort, "tree", {
    poll: true, aspect: "sources", poll_cursor: delta.poll_cursor,
  }))).toEqual({});
  // A cursor of another read is unknown in this scope: refused as a tool error, with no data.
  await expect(mcpCallTool(mcpPort, "tree", {
    poll: true, aspect: "requirements", poll_cursor: delta.poll_cursor,
  })).rejects.toThrow("Unknown poll cursor");

  const addedId = "SRC-BUG-39300";
  const added = JSON.parse(await mcpCallTool(mcpPort, "write_element", {
    intent: "create", id: addedId, aspect: "sources", element_type: "source", status: "draft",
    title: "Poll delta added", content: "An inserted row must not resend the existing rows.",
  }));
  expect(added.status).toBe("ok");
  const insertion = JSON.parse(await mcpCallTool(mcpPort, "tree", {
    poll: true, aspect: "sources", poll_cursor: delta.poll_cursor,
  }));
  expect(insertion.changes.some((change: any) => change.insert && change.value.id === addedId)).toBe(true);
  expect(JSON.stringify(insertion)).not.toContain("Poll delta after");
  const withInsertion = await page.evaluate(async () =>
    (window as PollWindow).__pollDeltaClient.callToolJson("tree", { aspect: "sources" }));
  expect(JSON.stringify(withInsertion)).toContain(addedId);
  expect(JSON.stringify(withInsertion)).toContain(id);

  // SRC-* deletion needs the confirmed force flag (COM-1849), as in every other e2e fixture.
  const deleted = JSON.parse(await mcpCallTool(mcpPort, "delete_element", { element_id: id, force: true }));
  expect(deleted.status).toBe("ok");
  const after = await page.evaluate(async () => {
    const client = (window as PollWindow).__pollDeltaClient;
    return Promise.all([
      client.callToolJson("tree", { aspect: "sources" }),
      client.callToolJson("list_all_elements", { fields: "tree" }),
    ]);
  });
  for (const answer of after) expect(JSON.stringify(answer)).not.toContain(id);
  await expect(page.locator(`[data-element-id="${id}"]`)).toHaveCount(0);
  expect(JSON.parse(await mcpCallTool(mcpPort, "delete_element", { element_id: addedId, force: true })).status).toBe("ok");
  await step(page, null, "poll-delta-tree-after-deletion");
});
