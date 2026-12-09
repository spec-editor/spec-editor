import fs from "node:fs";
import path from "node:path";
import { expect, type Locator, type Page, type TestInfo } from "@playwright/test";
import { test } from "./atlas-frames.js";
import { mcpCallTool, openElementViewByUrl, readPorts } from "./helpers.js";

// The fixture's local.yaml declares `.code-repo` as its only code root; the @implements index scans nothing else.
const FOLDER_ROOT = path.join(".code-repo", "e2e-uml-packages");

interface Seeded { ids: string[] }

/** Seed a module with `folders` code folders of `perFolder` components each; the
 * @implements index (marker comments in real files) gives every component its folder. */
async function seedModule(seeded: Seeded, module: string, base: number, folders: string[], perFolder: number,
  links: Array<[number, number]> = []) {
  const { mcpPort, projectDir } = readPorts();
  const write = async (args: Record<string, unknown>) => {
    const text = await mcpCallTool(mcpPort, "write_element", { intent: "create", derived_from: [], ...args });
    if (/"status":\s*"error"/.test(text)) throw new Error(`seed ${String(args.id)} refused: ${text}`);
    seeded.ids.push(String(args.id));
  };
  await write({ id: module, aspect: "modules", element_type: "module", title: `Nested packages ${module}` });
  const idOf = (n: number) => `COM-${base + n}`;
  for (let n = 0; n < folders.length * perFolder; n++) {
    const dir = path.join(projectDir, FOLDER_ROOT, module, folders[Math.floor(n / perFolder)]);
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, `file${n}.ts`), `/** @implements ${idOf(n)} */\nexport const value${n} = ${n};\n`);
    const targets = links.filter(([from]) => from === n).map(([, to]) => ({ role: "depends_on", target: idOf(to) }));
    await write({ id: idOf(n), aspect: "modules", element_type: "component", title: `Nested component ${n}`, parent: module,
      ...(targets.length ? { relationships: { depends_on: targets } } : {}) });
  }
}

async function cleanup(seeded: Seeded) {
  const { mcpPort, projectDir } = readPorts();
  for (const id of [...seeded.ids].reverse()) {
    await mcpCallTool(mcpPort, "delete_element", { element_id: id, force: true }).catch(() => undefined);
  }
  fs.rmSync(path.join(projectDir, FOLDER_ROOT), { recursive: true, force: true });
}

async function openModule(page: Page, testInfo: TestInfo, module: string) {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  const canvas = page.getByTestId("canvas");
  await expect(canvas).toBeVisible({ timeout: 60_000 });
  await expect(canvas).toHaveAttribute("data-layout-state", "ready", { timeout: 60_000 });
  await expect(canvas).toHaveAttribute("data-camera-state", "ready", { timeout: 60_000 });
  const open = async (node: Locator, name: string | RegExp) => {
    if (await node.getAttribute("data-expanded") !== "true") {
      await node.getByRole("button", { name: typeof name === "string" ? `Open ${name}` : name, exact: typeof name === "string" }).first().click();
    }
    await expect(node).toHaveAttribute("data-expanded", "true", { timeout: 30_000 });
    await expect(canvas).toHaveAttribute("data-camera-state", "ready", { timeout: 30_000 });
  };
  const aspect = canvas.getByTestId("aspect-modules");
  await expect(aspect).toBeVisible({ timeout: 30_000 });
  await open(aspect, /^Open /);
  const frame = canvas.getByTestId(`element-${module}`);
  await expect(frame).toBeVisible({ timeout: 30_000 });
  await open(frame, module);
  const shot = async (name: string) => {
    await page.evaluate(() => document.fonts.ready);
    const file = testInfo.outputPath(`${name}.png`);
    await page.screenshot({ path: file });
    await testInfo.attach(name, { path: file, contentType: "image/png" });
  };
  const noErrorToast = () =>
    expect(page.locator('.atlas-update-error, .atlas-validation-errors, .toast-error, [data-testid="error-toast"]')).toHaveCount(0);
  return { canvas, frame, shot, noErrorToast };
}

/**
 * A module with more than 20 direct components: its frame shows nested UML packages named
 * after the code folders of the components' @implements files, not a flat grid. The console
 * guard comes from atlas-frames (every console error fails the test).
 *
 * @implements REQ-413
 */
test("opened module with many components shows packages named after code folders @uml-nested-packages", async ({ page }, testInfo) => {
  test.setTimeout(240_000);
  const seeded: Seeded = { ids: [] };
  try {
    await seedModule(seeded, "MOD-9201", 9200, ["alpha", "beta"], 12);
    const { canvas, frame, shot, noErrorToast } = await openModule(page, testInfo, "MOD-9201");
    const packages = canvas.locator('[data-testid^="group-@package:MOD-9201"]');
    await expect(packages).toHaveCount(2, { timeout: 30_000 });
    await expect(frame.locator(".uml-stereotype").first()).toHaveText("«subsystem»");
    await expect(packages.locator(".uml-stereotype").first()).toHaveText("«package»");
    await expect(packages.locator(".uml-name")).toHaveText(["alpha", "beta"]);
    await shot("uml-nested-packages");
    await noErrorToast();
  } finally {
    await cleanup(seeded);
  }
});

/**
 * Above about 20 boxes the packages start collapsed with a count chip; clicking the chip
 * expands the package in place, and links between collapsed packages are one arrow with the record count.
 *
 * @implements REQ-414
 */
test("collapsed packages show count chip, expand in place and aggregate arrows @uml-package-collapse", async ({ page }, testInfo) => {
  test.setTimeout(240_000);
  const seeded: Seeded = { ids: [] };
  try {
    // Two components of "right" depend on two of "left" (created first): two records, one aggregated arrow.
    await seedModule(seeded, "MOD-9211", 9210, ["left", "right"], 12, [[12, 0], [13, 1]]);
    const { canvas, frame, shot, noErrorToast } = await openModule(page, testInfo, "MOD-9211");
    const packages = canvas.locator('[data-testid^="group-@package:MOD-9211"]');
    await expect(packages).toHaveCount(2, { timeout: 30_000 });
    for (const pkg of await packages.all()) await expect(pkg).toHaveAttribute("data-expanded", "false");
    const chips = canvas.locator('[data-testid^="package-children-@package:MOD-9211"]');
    await expect(chips).toHaveCount(2);
    await expect(chips.first()).toHaveText("12");
    await expect(canvas.locator('[data-testid="uml-edge"][data-record-count="2"]')).toHaveCount(1, { timeout: 30_000 });
    await shot("uml-package-collapsed");

    await chips.first().click();
    await expect(packages.first()).toHaveAttribute("data-expanded", "true", { timeout: 30_000 });
    await expect(frame).toHaveAttribute("data-expanded", "true");
    await expect(canvas.getByTestId("element-COM-9210")).toBeVisible({ timeout: 30_000 });
    await shot("uml-package-expanded");
    await noErrorToast();
  } finally {
    await cleanup(seeded);
  }
});

/**
 * A module with 20 or fewer direct components keeps the flat look: no package, every
 * component box direct inside the «subsystem» frame, nothing collapsed.
 *
 * @implements REQ-415
 */
test("small module with 20 or fewer components has no packages @uml-small-frame", async ({ page }, testInfo) => {
  test.setTimeout(240_000);
  const seeded: Seeded = { ids: [] };
  try {
    await seedModule(seeded, "MOD-9221", 9220, ["alpha", "beta"], 4);
    const { canvas, frame, shot, noErrorToast } = await openModule(page, testInfo, "MOD-9221");
    await expect(frame.locator(".uml-stereotype").first()).toHaveText("«subsystem»");
    await expect(canvas.getByTestId("element-COM-9220")).toBeVisible({ timeout: 30_000 });
    await expect(canvas.getByTestId("element-COM-9227")).toBeVisible();
    await expect(canvas.locator('[data-testid^="group-@package:MOD-9221"]')).toHaveCount(0);
    await expect(canvas.locator('[data-testid^="package-children-"]')).toHaveCount(0);
    await shot("uml-small-frame");
    await noErrorToast();
  } finally {
    await cleanup(seeded);
  }
});
