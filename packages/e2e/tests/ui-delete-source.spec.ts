import fs from "node:fs";
import path from "node:path";
import { test } from "./console-guard.js";
import { expect } from "@playwright/test";
import { mcpCallTool, openView, selectFromElementTree } from "./helpers.js";
import { FIXTURE_PROJECT_KEY } from "../fixture-project.js";

/** @implements COM-1849 -- UI confirmation works on an independently launched server. */
test("source delete confirms, archives and removes the tree item @source-delete-ui @mcp-write-delete", async ({ page, stand }, testInfo) => {
  const id = "SRC-9849";
  const content = "Human-confirmed source deletion audit fixture.";
  const identity = { project_key: FIXTURE_PROJECT_KEY, project_path: stand.projectDir };
  const call = async (tool: string, args: Record<string, unknown>) => JSON.parse(await mcpCallTool(
    stand.mcpPort, tool, tool === "write_element" || tool === "delete_element" ? { ...identity, ...args } : args,
  ));
  expect(await call("write_element", {
    intent: "create", aspect: "sources", element_type: "source", id, title: "Delete source confirmation", content, derived_from: [],
  })).toMatchObject({ status: "ok" });

  // On the guarded server an agent request still leaves the source intact.
  if (process.env.SPEC_EDITOR__RESTRICT_SOURCE_DELETION !== "false") {
    expect(await call("delete_element", { element_id: id })).toMatchObject({ status: "error", message: expect.stringContaining("protected") });
  }

  const deletes: Record<string, unknown>[] = [];
  page.on("request", (request) => {
    if (request.method() !== "POST" || !request.url().endsWith("/mcp")) return;
    const body = request.postDataJSON();
    if (body?.params?.name === "delete_element") deletes.push(body.params.arguments);
  });
  await openView(page, "diagram");
  await selectFromElementTree(page, id);
  const treeItem = page.locator(`.element-item[data-element-id="${id}"]`);
  await expect(treeItem).toBeVisible();
  const openDelete = async () => {
    await page.getByTestId("element-card-overflow-btn").click();
    await page.getByTestId("edit-detail-delete-btn").click();
    await expect(page.getByRole("alertdialog")).toContainText(`Delete ${id}?`);
  };
  await openDelete();
  expect(deletes).toEqual([]);
  await testInfo.attach("source-delete-confirmation", { body: await page.screenshot(), contentType: "image/png" });
  await page.getByTestId("edit-confirm-cancel").click();
  expect(deletes).toEqual([]);
  await expect(treeItem).toBeVisible();
  expect(await call("read_element", { element_id: id })).toMatchObject({ id });

  await openDelete();
  await page.getByTestId("edit-confirm-confirm").click();
  await expect(treeItem).toHaveCount(0);
  expect(deletes).toEqual([expect.objectContaining({ element_id: id, force: true, ...identity })]);
  const list = await call("list_all_elements", { fields: "tree" });
  expect(list.elements.some((element: { id: string }) => element.id === id)).toBe(false);
  const archiveDir = path.join(stand.projectDir, "aspects", "_deleted");
  const archives = fs.readdirSync(archiveDir).filter((file) => file.startsWith(`${id}_`));
  expect(archives).toHaveLength(1);
  expect(JSON.parse(fs.readFileSync(path.join(archiveDir, archives[0]), "utf8"))).toMatchObject({ id, content, aspect: "sources" });
  await testInfo.attach("source-deleted", { body: await page.screenshot(), contentType: "image/png" });
});
