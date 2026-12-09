import { expect, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * REQ-400 — when one part of the element card cannot load (here the
 * task_records projection read of load_card), the card still shows the
 * element's own text and names the failed part; no error toast or screen
 * error replaces the card.
 *
 * @implements REQ-400
 */
test.use({ ownModel: true });

const FAILURE = "Failed to load projection 'task_records': database is locked";

test("REQ-400 a failed task_records part is named and the element text still shows @card-part-failure", async ({ page }, testInfo) => {
  let failedReads = 0;
  await page.route("**/mcp", async (route: Route) => {
    let body: { params?: { name?: string; arguments?: { element_id?: string } } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    if (body?.params?.name !== "load_card" || body.params.arguments?.element_id !== "REQ-099") return route.continue();
    const response = await route.fetch();
    const envelope = JSON.parse(await response.text());
    const card = JSON.parse(envelope.result.content[0].text);
    card.part_errors = { ...card.part_errors, task_records: FAILURE };
    envelope.result.content[0].text = JSON.stringify(card);
    failedReads += 1;
    await route.fulfill({ response, body: JSON.stringify(envelope) });
  });

  await openElementViewByUrl(page, { elementId: "REQ-099", time: "design", media: "text", viewTestId: "element-design-text" });
  await expect.poll(() => failedReads, { message: "load_card answered with the task_records part failed" }).toBeGreaterThan(0);

  await expect(page.getByTestId("element-design-text-prose").first()).toContainText("Every MCP tool that a time × media screen");
  const failures = page.getByTestId("card-part-failures");
  await expect(failures).toHaveCount(1);
  await expect(failures).toContainText("task_records");
  await expect(failures).toContainText("database is locked");
  await expect(page.getByTestId("screen-read-message")).toHaveCount(0);
  await expect(page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]')).toHaveCount(0);
  await testInfo.attach("card-part-failure", { body: await page.screenshot(), contentType: "image/png" });
});
