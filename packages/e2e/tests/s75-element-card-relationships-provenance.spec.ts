import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { deleteElementCard, mcpCallTool, openElementViewByUrl, readPorts, seedElementCard, step } from "./helpers.js";

/**
 * S75 — Attributes, Relationships and Provenance of the element card: a host's
 * Attributes table shows `mcp_port` labelled from the methodology; Parent and
 * Children are the first two Relationships groups and no section of their own;
 * the relationship editor appears only after «Edit links»; «Show history»
 * opens the Run × Text log filtered to the element.
 *
 * @implements CON-095
 */
const HOST_ID = "HOST-975";
const SECTIONS = ["description", "attributes", "acceptance", "delivery", "relationships", "provenance"];

/** COM-1000 as the server gives it, with a child and one change added. */
const withChildren = (card: Record<string, unknown>) => ({
  ...card,
  children: ["COM-1001", "COM-1002"],
  titles: { ...(card.titles as Record<string, string>), "COM-1001": "First child", "COM-1002": "Second child" },
  changes: [
    { ts: "2026-10-12T10:00:00Z", agent: "analyst" },
    { ts: "2026-10-11T10:00:00Z", agent: "architect" },
    { ts: "2026-10-10T10:00:00Z", agent: "analyst" },
  ],
});

async function addChildren(page: Page) {
  await page.route("**/mcp", async (route: Route) => {
    let body: { params?: { name?: string; arguments?: { time?: string } } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "load_card" || (body.params.arguments?.time ?? "design-time") !== "design-time") return route.continue();
    const response = await route.fetch();
    const json = (await response.json()) as { result: { content: { type: string; text: string }[] } };
    json.result.content[0].text = JSON.stringify(withChildren(JSON.parse(json.result.content[0].text)));
    await route.fulfill({ response, json });
  });
}

test.beforeAll(async () => {
  const { mcpPort } = readPorts();
  await seedElementCard(mcpPort);
  const text = await mcpCallTool(mcpPort, "write_element", {
    intent: "create",
    id: HOST_ID,
    aspect: "implementation",
    element_type: "host",
    title: "Card fixture stand",
    derived_from: [],
    attributes: { kind: "local", mcp_port: 3975 },
  });
  if (/"status":\s*"error"/.test(text)) throw new Error(`seed ${HOST_ID} refused: ${text}`);
});

test.afterAll(async () => {
  const { mcpPort } = readPorts();
  await mcpCallTool(mcpPort, "delete_element", { element_id: HOST_ID, force: true });
  await deleteElementCard(mcpPort);
});

test("S75 host attributes are labelled from the methodology @element-card-relationships-provenance @mcp-write-delete", async ({ page }) => {
  const methodology = JSON.parse(await mcpCallTool(readPorts().mcpPort, "get_methodology", {})) as {
    aspects: { element_types: { name: string; attributes?: { name: string; title: string }[] }[] }[];
  };
  const label = methodology.aspects
    .flatMap((a) => a.element_types)
    .find((t) => t.name === "host")
    ?.attributes?.find((a) => a.name === "mcp_port")?.title;
  expect(label, "the methodology declares mcp_port for a host").toBeTruthy();

  await openElementViewByUrl(page, { elementId: HOST_ID, time: "design", media: "text", viewTestId: "element-design-text" });
  const row = page.locator('[data-card-section="attributes"] tr[data-attr="mcp_port"]');
  // The label is the short name; the methodology's title is the tooltip, never the label.
  await expect(row.locator("th")).toHaveText("mcp_port");
  await expect(row.locator("th")).toHaveAttribute("title", label as string);
  await expect(row.locator("td")).toHaveText("3975");
  // A declared attribute the element leaves empty is not listed at all.
  const cells = page.locator('[data-card-section="attributes"] tbody tr td');
  expect(await cells.allTextContents()).not.toContain("—");
  expect((await cells.allTextContents()).every((t) => t.trim() !== "")).toBe(true);
  await step(page, null, "element-card-host-attributes");
});

test("S75 relationship groups, Edit links and Show history @element-card-relationships-provenance @mcp-write-delete", async ({ page }) => {
  await addChildren(page);
  await openElementViewByUrl(page, { elementId: "COM-1000", time: "design", media: "text", viewTestId: "element-design-text" });
  const body = page.locator('[data-testid="element-design-text"] .element-design-text-body');

  // Parent and Children are the first two groups; the card has no section of their own.
  const relationships = body.locator('[data-card-section="relationships"]');
  const groups = relationships.getByTestId("design-link-group");
  await expect(groups.first()).toBeVisible();
  expect((await groups.evaluateAll((els) => els.map((e) => e.getAttribute("data-role")))).slice(0, 2)).toEqual(["parent", "children"]);
  await expect(groups.nth(0).locator("h5")).toHaveText("Parent");
  await expect(groups.nth(1).locator("h5")).toHaveText("Children");
  await expect(groups.nth(0).getByTestId("design-link-chip")).toHaveText("MOD-003 · VS Code extension");
  await expect(groups.nth(1).getByTestId("design-link-chip")).toHaveText(["COM-1001 · First child", "COM-1002 · Second child"]);
  expect(await body.locator("[data-card-section]").evaluateAll((els) => els.map((e) => e.getAttribute("data-card-section")))).toEqual(SECTIONS);

  // The editor appears only after «Edit links».
  await expect(relationships.getByTestId("edit-rel-editor")).toHaveCount(0);
  await relationships.getByTestId("design-edit-links").click();
  await expect(relationships.getByTestId("edit-rel-editor")).toBeVisible();
  await step(page, null, "element-card-edit-links");

  // Provenance: the sources with titles, the last 3 changes and «Show history».
  const provenance = body.locator('[data-card-section="provenance"]');
  await expect(provenance.getByTestId("design-provenance-source")).toHaveText("SRC-BUG-397 · VS Code migrates the MCP definition");
  await expect(provenance.getByTestId("design-provenance-change")).toHaveCount(3);
  await step(page, null, "element-card-provenance");
  await provenance.getByTestId("design-show-history").click();
  await expect(page).toHaveURL(/time=run/);
  await expect(page).toHaveURL(/media=text/);
  await expect(page).toHaveURL(/element=COM-1000/);
  await expect(page.getByTestId("element-runtime-text")).toBeVisible({ timeout: 15_000 });
  await step(page, null, "element-card-show-history");
});
