/** @implements REQ-504 — a screen recovers from cursors the server does not know. */
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openView, readPorts, step } from "./helpers.js";

interface WireRead {
  /** The cursor the screen sent, as it holds it. */
  sent?: string;
  /** The cursor the screen was given by the answer. */
  issued?: string;
  refused: boolean;
}

test("an unknown poll cursor is dropped and the tree stays current @poll-cursor-recovery @mcp-write-delete", async ({ page }) => {
  const { mcpPort } = readPorts();
  const id = "SRC-BUG-50401";
  const created = JSON.parse(await mcpCallTool(mcpPort, "write_element", {
    intent: "create", id, aspect: "sources", element_type: "source", status: "draft",
    title: "Cursor recovery before", content: "Isolated poll cursor recovery fixture.",
  }));
  expect(created.status).toBe("ok");
  const errors: string[] = [];
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });

  // The screen sees each cursor marked with the number of losses before it was
  // issued. A cursor from before a loss is refused every time it is sent, and a
  // later answer never gives the screen that same cursor again.
  let losses = 0;
  let inFlight = 0;
  const reads = new Map<string, WireRead[]>();
  await page.route("**/mcp", async (route) => {
    const post = route.request().postDataJSON();
    const args = post?.params?.arguments;
    if (!args?.poll) return route.continue();
    inFlight++;
    try {
      const key = JSON.stringify([post.params.name, { ...args, poll_cursor: undefined }]);
      const read: WireRead = { sent: args.poll_cursor, refused: false };
      reads.set(key, [...(reads.get(key) ?? []), read]);
      const epoch = losses;
      if (read.sent) {
        const [issuedAt, cursor] = read.sent.split(":");
        args.poll_cursor = Number(issuedAt) < epoch ? "forgotten" : cursor;
      }
      const response = await route.fetch({ postData: JSON.stringify(post) });
      const envelope = await response.json();
      const content = envelope.result.content[0];
      read.refused = content.text.includes("Unknown poll cursor");
      const answer = JSON.parse(content.text);
      if (answer.poll_cursor) {
        read.issued = answer.poll_cursor = `${epoch}:${answer.poll_cursor}`;
        content.text = JSON.stringify(answer);
      }
      const headers = response.headers();
      delete headers["content-length"];
      delete headers["content-encoding"];
      await route.fulfill({ status: response.status(), headers, body: JSON.stringify(envelope) });
    } finally {
      inFlight--;
    }
  });

  await openView(page, "diagram");
  const tree = page.locator('[data-spec-id="WID-014"]');
  await expect(tree.locator(".aspect-count").first()).toBeVisible();
  await page.evaluate(() => { (window as Window & { __notReloaded?: boolean }).__notReloaded = true; });
  await expect.poll(() => inFlight, { message: "no polled read is in flight at the loss" }).toBe(0);

  // The loss: every cursor the screen holds now is unknown from here on.
  const held = new Map([...reads].filter(([, log]) => log.some((read) => read.issued))
    .map(([key, log]) => [key, log.length]));
  const treeReads = [...held.keys()].filter((key) => JSON.parse(key)[0] === "list_all_elements");
  expect(treeReads.length, "the screen holds a tree cursor").toBeGreaterThan(0);
  losses++;

  const row = page.locator(`[data-element-id="${id}"]`);
  const edit = async (title: string) => {
    const edited = JSON.parse(await mcpCallTool(mcpPort, "write_element", { intent: "update", id, title }));
    expect(edited.status).toBe("ok");
  };
  await edit("Cursor recovery after");
  await tree.locator(".tree-search input").fill(id);
  await expect(row).toContainText("Cursor recovery after");
  await expect.poll(() => inFlight).toBe(0);

  const beforeSecondEdit = new Map(treeReads.map((key) => [key, reads.get(key)!.length]));
  await edit("Cursor recovery again");
  await expect(row).toContainText("Cursor recovery again");
  await expect.poll(() => treeReads.every((key) => reads.get(key)!.length > beforeSecondEdit.get(key)!),
    { message: "every tree read is polled again after the second edit" }).toBe(true);
  await expect.poll(() => inFlight).toBe(0);

  for (const [key, log] of reads) {
    const heldReads = held.get(key);
    const after = log.slice(heldReads ?? 0);
    // A held read that the screen did not repeat has sent nothing to check.
    if (heldReads === undefined || after.length === 0) {
      expect(log.filter((read) => read.refused), `${key}: no refusal without a lost cursor`).toEqual([]);
      continue;
    }
    const [refusal, ...recovered] = after;
    const lost = log.slice(0, heldReads).findLast((read) => read.issued)!.issued;
    expect(refusal, `${key}: the lost cursor is refused`).toMatchObject({ sent: lost, refused: true });
    expect(recovered.length, `${key}: the read is repeated`).toBeGreaterThan(0);
    expect(recovered[0].sent, `${key}: the repeat has no cursor`).toBeUndefined();
    let current: string | undefined;
    for (const [index, read] of recovered.entries()) {
      expect(read.refused, `${key}: one refusal only`).toBe(false);
      if (index > 0) expect(read.sent, `${key}: later reads send the new cursor`).toBe(current);
      current = read.issued ?? current;
      expect(current, `${key}: the repeat issues a new cursor`).toMatch(/^1:/);
    }
  }
  for (const key of treeReads) {
    expect(reads.get(key)!.filter((read) => read.refused), `${key}: the tree cursor was lost`).toHaveLength(1);
  }

  expect(await page.evaluate(() => (window as Window & { __notReloaded?: boolean }).__notReloaded),
    "the page was not reloaded").toBe(true);
  await expect(page.getByText("Unknown poll cursor")).toHaveCount(0);
  // Next.js keeps an empty route announcer with the alert role.
  await expect(page.getByRole("alert").filter({ hasText: /\S/ })).toHaveCount(0);
  expect(errors).toEqual([]);
  await step(page, null, "poll-cursor-recovery-tree");
  await page.unrouteAll({ behavior: "ignoreErrors" });
  expect(JSON.parse(await mcpCallTool(mcpPort, "delete_element", { element_id: id, force: true })).status).toBe("ok");
});
