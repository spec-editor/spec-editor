import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * S74 — the colour theme switch (WID-107): the choice is stored per browser
 * and applied before first paint, every colour comes from a CSS custom
 * property, diagrams and graphs are re-rendered on switch, and the VS Code
 * webview follows the editor theme while the state is Default. Run with
 * `--grep "@theme-switch cycle|persist|no-hex|diagrams|vscode"`.
 *
 * @implements WID-107
 * @implements REQ-219
 * @implements CON-101
 * @implements REQ-128
 * @implements REQ-129
 * @implements CON-102
 */
type Choice = "default" | "light" | "dark";

const here = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(here, "..", "..", "..");
const html = (page: Page) => page.locator("html");
const themeSwitch = (page: Page) => page.locator('[data-spec-id="WID-107"]');
const storedTheme = (page: Page) => page.evaluate(() => localStorage.getItem("theme"));

/** Activates the switch until it reaches `choice` (at most one full cycle). */
async function pick(page: Page, choice: Choice): Promise<void> {
  for (let i = 0; i < 3; i++) {
    if ((await themeSwitch(page).getAttribute("data-theme-choice")) === choice) return;
    // REQ-176: a view that hosts its own toolbar folds the switch into "More controls".
    if (!(await themeSwitch(page).isVisible())) await page.getByRole("button", { name: "More controls" }).click();
    await themeSwitch(page).click();
  }
  await expect(themeSwitch(page)).toHaveAttribute("data-theme-choice", choice);
}

/** The computed colour a CSS custom property currently resolves to. */
function cssVar(page: Page, name: string): Promise<string> {
  return page.evaluate((n) => {
    const probe = document.createElement("span");
    probe.style.color = `var(${n})`;
    document.body.appendChild(probe);
    const colour = getComputedStyle(probe).color;
    probe.remove();
    return colour;
  }, name);
}

/** One computed colour property of the first element matching `selector`. */
function computed(page: Page, selector: string, prop: "color" | "backgroundColor" | "fill"): Promise<string> {
  return page.evaluate(
    ({ selector, prop }) => getComputedStyle(document.querySelector(selector)!)[prop],
    { selector, prop },
  );
}

/** The palette on screen, read off the page background's luminance. */
async function palette(page: Page): Promise<"light" | "dark"> {
  const [r, g, b] = (await computed(page, "body", "backgroundColor")).match(/[\d.]+/g)!.map(Number);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b < 128 ? "dark" : "light";
}

/** Saves a screenshot into the test output and attaches it to the report. */
async function shot(page: Page, name: string): Promise<void> {
  const file = test.info().outputPath(`${name}.png`);
  await page.screenshot({ path: file, animations: "disabled" });
  await test.info().attach(name, { path: file, contentType: "image/png" });
}

/** The header button group, off any hover and focus, as the comparison image. */
async function headerShot(page: Page, name: string): Promise<Buffer> {
  await page.mouse.move(0, 0);
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  const file = test.info().outputPath(`${name}.png`);
  const png = await page.locator(".slim-toolbar").screenshot({ path: file, animations: "disabled" });
  await test.info().attach(name, { path: file, contentType: "image/png" });
  return png;
}

/** Pixels of two same-size PNGs differing by more than 2 in any channel (anti-aliasing aside), decoded in the page. */
function differingPixels(page: Page, a: Buffer, b: Buffer): Promise<number> {
  return page.evaluate(async ([a, b]) => {
    const pixels = async (b64: string) => {
      const img = await createImageBitmap(await (await fetch(`data:image/png;base64,${b64}`)).blob());
      const c = new OffscreenCanvas(img.width, img.height);
      const ctx = c.getContext("2d")!;
      ctx.drawImage(img, 0, 0);
      return ctx.getImageData(0, 0, img.width, img.height);
    };
    const [pa, pb] = [await pixels(a), await pixels(b)];
    if (pa.width !== pb.width || pa.height !== pb.height) return Number.POSITIVE_INFINITY;
    let n = 0;
    for (let i = 0; i < pa.data.length; i += 4) {
      if ([0, 1, 2, 3].some((k) => Math.abs(pa.data[i + k] - pb.data[i + k]) > 2)) n++;
    }
    return n;
  }, [a.toString("base64"), b.toString("base64")] as const);
}

test("S74 the switch is one top-right icon button cycling Default, Light, Dark with the build hint @theme-switch cycle", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "text" });
  const sw = themeSwitch(page);
  await expect(sw).toHaveCount(1);
  await expect(sw).toBeVisible();
  await expect(sw).toHaveAttribute("data-theme-choice", "default");

  // One compact icon button in the header group, top-right; no drop-down.
  expect(await sw.evaluate((el) => el.tagName)).toBe("BUTTON");
  await expect(sw).not.toHaveAttribute("aria-haspopup");
  await expect(page.locator(".slim-toolbar").locator('[data-spec-id="WID-107"]')).toHaveCount(1);
  const box = (await sw.boundingBox())!;
  expect(box.x + box.width).toBeGreaterThan(1440 - 240);
  expect(box.y).toBeLessThan(80);
  expect(box.width).toBeLessThan(64);
  expect((await sw.textContent())!.trim().length).toBeLessThanOrEqual(2);

  // REQ-219: the hint holds only the build data, never a theme name.
  const hint = (await sw.getAttribute("data-tip"))!;
  expect(hint).toMatch(/^Snapshot \S+ · Built \S+\nCommit \S+$/);
  expect(hint).not.toMatch(/Default|Light|Dark|theme/i);
  await expect(sw).toHaveAttribute("title", hint);
  await expect(page.getByTestId("about-open")).toHaveCount(0);
  await expect(page.getByTestId("build-revision")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /^About$/i })).toHaveCount(0);

  await sw.hover();
  const tooltip = page.getByRole("tooltip");
  await expect(tooltip).toBeVisible();
  // Check rendered whitespace: a newline in data-tip alone can still collapse.
  expect(await tooltip.innerText()).toBe(hint);
  await shot(page, "build-hint");

  const reference = await headerShot(page, "header-reference-default");
  await shot(page, "page-default");
  for (const [choice, label] of [["light", "Light"], ["dark", "Dark"], ["default", "Default"]] as const) {
    await sw.click();
    await expect(sw).toHaveAttribute("data-theme-choice", choice);
    await expect(sw).toHaveAccessibleName(new RegExp(label));
    await expect(sw).toHaveAttribute("data-tip", hint);
    await expect(sw).toHaveAttribute("title", hint);
    if (choice === "default") await expect(html(page)).not.toHaveAttribute("data-theme");
    else {
      await expect(html(page)).toHaveAttribute("data-theme", choice);
      await expect.poll(() => palette(page)).toBe(choice);
    }
    await sw.hover();
    await shot(page, `page-${choice}`);
  }
  // Back at Default the header looks exactly as at the start.
  expect(await differingPixels(page, reference, await headerShot(page, "header-default-again"))).toBe(0);
});

test("S74 the choice is stored under localStorage theme and applied before first paint @theme-switch persist", async ({ page }) => {
  // Records when data-theme first appears on <html>, on every (re)load.
  await page.addInitScript(() => {
    const w = window as unknown as { __themeSetAt: number | null };
    w.__themeSetAt = null;
    new MutationObserver(() => {
      if (w.__themeSetAt === null && document.documentElement?.hasAttribute("data-theme")) {
        w.__themeSetAt = performance.now();
      }
    }).observe(document, { attributes: true, subtree: true, attributeFilter: ["data-theme"] });
  });
  await openElementViewByUrl(page, { time: "design", media: "text" });
  await expect(themeSwitch(page)).toHaveAttribute("data-theme-choice", "default");
  await expect(html(page)).not.toHaveAttribute("data-theme");
  expect(await storedTheme(page)).toBeNull();

  await pick(page, "dark");
  await expect(html(page)).toHaveAttribute("data-theme", "dark");
  expect(await storedTheme(page)).toBe("dark");

  await page.reload({ waitUntil: "load" });
  await expect(html(page)).toHaveAttribute("data-theme", "dark");
  const firstPaint = await page.waitForFunction(
    () => performance.getEntriesByName("first-paint")[0]?.startTime,
  );
  const setAt = await page.evaluate(() => (window as unknown as { __themeSetAt: number | null }).__themeSetAt);
  expect(setAt).not.toBeNull();
  expect(setAt!).toBeLessThanOrEqual((await firstPaint.jsonValue()) as number);
  await expect(themeSwitch(page)).toHaveAttribute("data-theme-choice", "dark");

  await pick(page, "default");
  await expect(html(page)).not.toHaveAttribute("data-theme");
  expect(await storedTheme(page)).toBeNull();
});

/** Component sources REQ-128 audits: the frontend components and every installed plugin UI. */
const PLUGINS = path.join(REPO_ROOT, "plugins");
const AUDITED = [
  "packages/frontend/src/components",
  ...(fs.existsSync(PLUGINS) ? fs.readdirSync(PLUGINS).map((p) => `plugins/${p}/ui/src`) : []),
];
const HEX = /#[0-9a-fA-F]{3,8}\b/;

function sources(dir: string, out: string[] = []): string[] {
  if (!fs.existsSync(dir)) return out;
  for (const name of fs.readdirSync(dir)) {
    if (name === "node_modules" || name === "__tests__" || name === "test") continue;
    const p = path.join(dir, name);
    if (fs.statSync(p).isDirectory()) sources(p, out);
    else if (/\.(tsx?|css)$/.test(name) && !/\.test\.tsx?$/.test(name)) out.push(p);
  }
  return out;
}

/** Lines with a hex colour, comments and custom-property declarations aside. */
function hexLines(file: string): string[] {
  return fs
    .readFileSync(file, "utf8")
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .split("\n")
    .filter((l) => HEX.test(l) && !/^\s*--[\w-]+\s*:/.test(l))
    .map((l) => `${path.relative(REPO_ROOT, file)}: ${l.trim()}`);
}

test("S74 component sources hold no hex colour and computed colours equal the CSS variables @theme-switch no-hex", async ({ page }) => {
  const files = AUDITED.flatMap((dir) => sources(path.join(REPO_ROOT, dir)));
  expect(files.length).toBeGreaterThan(0);
  expect(files.flatMap(hexLines)).toEqual([]);

  // Sampled element + property -> the custom property it must resolve to.
  const SAMPLES = [
    ["body", "backgroundColor", "--bg"],
    ["body", "color", "--text"],
    ['[data-spec-id="WID-107"]', "backgroundColor", "--bg-input"],
    ['[data-spec-id="WID-107"]', "color", "--text-muted"],
  ] as const;
  await openElementViewByUrl(page, { time: "design", media: "text" });
  const backgrounds: string[] = [];
  for (const theme of ["dark", "light"] as const) {
    await pick(page, theme);
    await expect(html(page)).toHaveAttribute("data-theme", theme);
    await page.mouse.move(0, 0); // off the switch: its hover state is another variable
    for (const [selector, prop, variable] of SAMPLES) {
      await expect.poll(() => computed(page, selector, prop), { message: `${theme} ${selector} ${prop}` }).toBe(
        await cssVar(page, variable),
      );
    }
    backgrounds.push(await cssVar(page, "--bg"));
  }
  expect(backgrounds[0]).not.toBe(backgrounds[1]);
});

test("S74 the Mermaid SVG is rendered anew from the CSS variables on switch @theme-switch diagrams", async ({ page }) => {
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "design", media: "dynamic", window: "7d" });
  const svg = page.locator('[data-testid="interaction-diagram"] svg');
  await pick(page, "light");
  await expect(svg.locator("rect.actor-top").first()).toBeVisible();
  const lightId = await svg.getAttribute("id");
  const lightFill = await computed(page, '[data-testid="interaction-diagram"] svg rect.actor-top', "fill");
  expect(lightFill).toBe(await cssVar(page, "--accent"));

  await page.evaluate(() => ((window as unknown as { __noReload: boolean }).__noReload = true));
  await pick(page, "dark");
  await expect(html(page)).toHaveAttribute("data-theme", "dark");
  await expect.poll(() => svg.getAttribute("id")).not.toBe(lightId);
  await expect(svg.locator("rect.actor-top").first()).toBeVisible();
  const accent = await cssVar(page, "--accent");
  expect(accent).not.toBe(lightFill);
  expect(await computed(page, '[data-testid="interaction-diagram"] svg rect.actor-top', "fill")).toBe(accent);
  expect(await computed(page, '[data-testid="interaction-diagram"] svg text.actor tspan', "fill")).toBe(
    await cssVar(page, "--text"),
  );
  expect(await page.evaluate(() => (window as unknown as { __noReload?: boolean }).__noReload)).toBe(true);
});

test("S74 the graph canvas is rendered anew from the CSS variables on switch @theme-switch diagrams", async ({ page }) => {
  // REQ-178: design × image is the embedded Atlas; the host GraphCanvas lives on in run × image only.
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "run", media: "image", view: "lifecycle", viewTestId: "view-run-image" });
  const canvas = page.locator(".graph-canvas").first();
  await pick(page, "light");
  await expect(canvas.locator(".graph-node-card").first()).toBeVisible();
  const lightVersion = Number(await canvas.getAttribute("data-theme-version"));
  const lightFill = await computed(page, ".graph-node-card", "backgroundColor");
  expect(lightFill).toBe(await cssVar(page, "--bg-panel"));

  await page.evaluate(() => ((window as unknown as { __noReload: boolean }).__noReload = true));
  await pick(page, "dark");
  await expect(html(page)).toHaveAttribute("data-theme", "dark");
  await expect.poll(async () => Number(await canvas.getAttribute("data-theme-version"))).toBeGreaterThan(lightVersion);
  await expect(canvas.locator(".react-flow")).toHaveClass(/\bdark\b/);
  const panel = await cssVar(page, "--bg-panel");
  expect(panel).not.toBe(lightFill);
  await expect.poll(() => computed(page, ".graph-node-card", "backgroundColor")).toBe(panel);
  expect(await computed(page, ".graph-node-card__title", "color")).toBe(await cssVar(page, "--text"));
  expect(await page.evaluate(() => (window as unknown as { __noReload?: boolean }).__noReload)).toBe(true);
});

/** Sets the theme class VS Code keeps on the webview's <body>. */
function setEditorTheme(page: Page, theme: "light" | "dark"): Promise<void> {
  return page.evaluate((t) => {
    document.body.classList.remove("vscode-light", "vscode-dark");
    document.body.classList.add(`vscode-${t}`);
  }, theme);
}

test("S74 webview: Default follows the editor theme class, Light and Dark override it @theme-switch vscode", async ({ page }) => {
  // The webview host: VS Code puts its theme class on <body> before the app
  // starts. The OS scheme is the opposite one, so only the class can explain
  // the palette.
  await page.emulateMedia({ colorScheme: "light" });
  await page.addInitScript(() => {
    const mo = new MutationObserver(() => {
      if (!document.body) return;
      document.body.classList.add("vscode-dark");
      mo.disconnect();
    });
    mo.observe(document, { childList: true, subtree: true });
  });
  await openElementViewByUrl(page, { time: "design", media: "text" });
  await expect(themeSwitch(page)).toHaveAttribute("data-theme-choice", "default");
  await expect(html(page)).toHaveAttribute("data-theme", "dark");
  await expect.poll(() => palette(page)).toBe("dark");

  await page.emulateMedia({ colorScheme: "dark" });
  await setEditorTheme(page, "light");
  await expect(html(page)).toHaveAttribute("data-theme", "light");
  await expect.poll(() => palette(page)).toBe("light");

  await pick(page, "light");
  await setEditorTheme(page, "dark");
  await expect(html(page)).toHaveAttribute("data-theme", "light");
  await expect.poll(() => palette(page)).toBe("light");

  await pick(page, "dark");
  await setEditorTheme(page, "light");
  await expect(html(page)).toHaveAttribute("data-theme", "dark");
  await expect.poll(() => palette(page)).toBe("dark");
});
