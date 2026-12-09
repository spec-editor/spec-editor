import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import type { Locator, Page } from "@playwright/test";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openWorkspace, readPorts, step, uiLabel } from "./helpers.js";

/**
 * S21 — Workspace "files" tab (WID-066): the logs/+e2e/ tree built from the
 * MCP HTTP server's `GET /files/tree|content|stream` routes, a scrollable
 * text viewer, an embedded HTML5 video player (play and seek both advance
 * `currentTime`, with no file download), the refresh button, and the
 * empty-root "no files" state — every assertion addressed through the
 * panel's own `data-spec-id="WID-066"` rather than a bare CSS selector.
 *
 * `scripts/e2e_fixture.py` never creates `logs/` or `e2e/` in the fixture
 * project, so this file's first `describe` runs against that natural
 * absence for the "no files" case before the second `describe`'s
 * `beforeAll` populates both roots — a long log (the scroll check), a
 * nested dir (proves the tree recurses), and a real short `.webm` built
 * once with `ffmpeg` (already an e2e-kit dependency for demo filming — see
 * `packages/e2e-kit/src/film.ts`), since Chromium never advances
 * `currentTime` on the placeholder EBML bytes
 * `tests/fixtures/files_browser/` uses for the Python-level HTTP tests.
 */

async function openFilesTab(page: Page): Promise<Locator> {
  await openWorkspace(page);
  await page.locator('[data-testid="workspace-tab-files"]').click();
  const panel = page.locator('[data-spec-id="WID-066"]');
  await expect(panel).toBeVisible();
  return panel;
}

test.describe("S21 Workspace files tab — empty logs/ and e2e/ (WID-066)", () => {
  // The fixture project survives between runs: drop what the populated
  // describe below left behind.
  test.beforeAll(() => {
    const { projectDir } = readPorts();
    for (const dir of ["logs", "e2e"]) {
      fs.rmSync(path.join(projectDir, dir), { recursive: true, force: true });
      fs.mkdirSync(path.join(projectDir, dir), { recursive: true });
    }
  });

  test("no files in either root renders the \"no files\" state", async ({ page }) => {
    const panel = await openFilesTab(page);
    const tree = panel.locator('[data-testid="files-panel-tree"]');
    await expect(tree.getByText(uiLabel("filesEmpty"))).toHaveCount(3); // logs/, e2e/ and the media/ root
    await step(page, null, "Files tab: empty logs/ and e2e/");
  });
});

test.describe("S21 Workspace files tab — populated logs/ and e2e/ (WID-066)", () => {
  const webmName = "demo.webm";

  test.beforeAll(() => {
    const ports = readPorts();
    const logsDir = path.join(ports.projectDir, "logs");
    const archiveDir = path.join(logsDir, "archive");
    const e2eDir = path.join(ports.projectDir, "e2e");
    fs.mkdirSync(archiveDir, { recursive: true });
    fs.mkdirSync(e2eDir, { recursive: true });

    const lines = Array.from({ length: 200 }, (_, i) => `line ${i + 1}: run output`);
    fs.writeFileSync(path.join(logsDir, "run.log"), lines.join("\n"), "utf8");
    fs.writeFileSync(path.join(archiveDir, "old.log"), "archived run\n", "utf8");

    const webmPath = path.join(e2eDir, webmName);
    const result = spawnSync(
      "ffmpeg",
      [
        "-y",
        "-f", "lavfi",
        "-i", "testsrc=size=320x240:rate=10",
        "-t", "3",
        "-c:v", "libvpx",
        "-b:v", "200k",
        webmPath,
      ],
      { encoding: "utf8" },
    );
    if (result.status !== 0) {
      throw new Error(`ffmpeg failed to build the S21 video fixture:\n${result.stderr}`);
    }
  });

  test("builds the logs/ and e2e/ tree from the MCP HTTP server", async ({ page }) => {
    const panel = await openFilesTab(page);

    await expect(panel.locator('[data-testid="files-panel-file-logs-run.log"]')).toBeVisible();
    await expect(panel.locator(`[data-testid="files-panel-file-e2e-${webmName}"]`)).toBeVisible();

    // The nested logs/archive/ dir is open by default, which proves the tree is
    // read recursively, not just one level deep...
    await expect(panel.locator('[data-testid="files-panel-file-logs-archive/old.log"]')).toBeVisible();
    // ...and its toggle collapses it.
    await panel.locator('[data-testid="files-panel-dir-logs-archive"]').click();
    await expect(panel.locator('[data-testid="files-panel-file-logs-archive/old.log"]')).toHaveCount(0);
    await step(page, null, "Files tab: logs/ and e2e/ tree");
  });

  test("opens a text log's content in a scrollable viewer", async ({ page }) => {
    const panel = await openFilesTab(page);
    await panel.locator('[data-testid="files-panel-file-logs-run.log"]').click();

    const textPane = panel.locator('[data-testid="files-panel-text"]');
    await expect(textPane).toBeVisible();
    await expect(textPane).toContainText("line 1: run output");
    await expect(textPane).toContainText("line 200: run output");

    const isScrollable = await textPane.evaluate((el) => el.scrollHeight > el.clientHeight);
    expect(isScrollable).toBe(true);

    await textPane.evaluate((el) => {
      el.scrollTop = el.scrollHeight;
    });
    await expect.poll(() => textPane.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
    await step(page, null, "Files tab: text viewer scroll");
  });

  test("plays and seeks a .webm from e2e/ with the embedded player, without downloading it", async ({ page }) => {
    const panel = await openFilesTab(page);
    const downloads: string[] = [];
    page.on("download", () => downloads.push("download"));

    await panel.locator(`[data-testid="files-panel-file-e2e-${webmName}"]`).click();
    const video = panel.locator('[data-testid="files-panel-video"]');
    await expect(video).toBeVisible();
    await expect(video).toHaveAttribute("src", new RegExp(`/files/stream\\?root=e2e&path=${webmName}$`));

    await video.evaluate((el: HTMLVideoElement) => el.play());
    await expect
      .poll(() => video.evaluate((el: HTMLVideoElement) => el.currentTime), { timeout: 10_000 })
      .toBeGreaterThan(0);
    await video.evaluate((el: HTMLVideoElement) => el.pause());

    await video.evaluate((el: HTMLVideoElement) => {
      el.currentTime = 2;
    });
    await expect.poll(() => video.evaluate((el: HTMLVideoElement) => el.currentTime)).toBeGreaterThan(1.5);

    expect(downloads).toHaveLength(0);
    await step(page, null, "Files tab: video play + seek");
  });

  test("refresh re-reads the file list, picking up a file added after the initial load", async ({ page }) => {
    const panel = await openFilesTab(page);
    await expect(panel.locator('[data-testid="files-panel-file-logs-late.log"]')).toHaveCount(0);

    const ports = readPorts();
    fs.writeFileSync(path.join(ports.projectDir, "logs", "late.log"), "added after load\n", "utf8");

    await panel.locator('[data-testid="files-panel-refresh"]').click();
    await expect(panel.locator('[data-testid="files-panel-file-logs-late.log"]')).toBeVisible();
    await step(page, null, "Files tab: refresh picks up a new file");
  });
});
