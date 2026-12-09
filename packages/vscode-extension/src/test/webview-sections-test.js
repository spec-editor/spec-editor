/**
 * @implements COM-2022 — exercise the live menu, including every registered view.
 * @implements COM-2024 — reject errors and save each rendered menu section.
 */
"use strict";
const assert = require("node:assert/strict");

// VS Code forwards extension-host stderr as console errors; its built-in
// extensions emit Node deprecation warnings even in an empty window.
const HOST_DEPRECATION = /\[Extension Host\].*\[DEP\d+\] DeprecationWarning/;

/** Capture Chromium errors, including resource/CSP errors which console.error hooks miss. */
function consoleGuard(context, currentSection) {
  const errors = [];
  const onConsole = (message) => {
    if (message.type() === "error" && !HOST_DEPRECATION.test(message.text())) {
      errors.push(`${currentSection()}: ${message.text()} (${message.location().url})`);
    }
  };
  const onError = (event) => errors.push(`${currentSection()}: ${event.error().stack}`);
  context.on("console", onConsole);
  context.on("weberror", onError);
  return {
    errors,
    assertClean: () => assert.deepEqual(errors, [], `Console errors:\n${errors.join("\n")}`),
    dispose: () => {
      context.off("console", onConsole);
      context.off("weberror", onError);
    },
  };
}

function assertCoverage(registered, visited) {
  assert.ok(registered.length > 0, "No registered menu views");
  const missing = registered.filter((id) => !visited.includes(id));
  assert.deepEqual(missing, [], `Menu views were not opened: ${missing.join(", ")}`);
}

async function smokeSections(frame, { expectedPlugins, onSection, screenshot, report }) {
  const failures = [];
  const check = async (name, action) => {
    onSection(name);
    try {
      await action();
    } catch (error) {
      failures.push(`${name}: ${error.stack || error}`);
    }
  };

  // @implements COM-2027 — exercise the current registry and diagram tool
  // through the real webview -> extension -> MCP bridge in both plugin modes.
  await check("kept MCP tools", async () => {
    const registry = await frame.evaluate(() => window.__vscode_mcp("tools/list", {}));
    const names = registry.tools.map((tool) => tool.name);
    report.keptTools = ["write_element", "write_elements", "generate_diagram", "request_clarification"];
    for (const name of report.keptTools) {
      assert.ok(names.includes(name), `Kept MCP tool is missing: ${name}`);
    }
    const result = await frame.evaluate(() => window.__vscode_mcp("tools/call", {
      name: "generate_diagram",
      arguments: { aspect: "modules", diagram_type: "flowchart", engine: "template" },
    }));
    assert.ok(!result.isError, JSON.stringify(result));
    const diagram = JSON.parse(result.content[0].text);
    assert.ok(!diagram.error, JSON.stringify(diagram));
    assert.ok(diagram.diagram?.trim(), "generate_diagram must return Mermaid");
  });

  await frame.waitForFunction(() => window.__specEditor?.plugins.status === "ready", null, { timeout: 90_000 });
  const plugins = await frame.evaluate(() => window.__specEditor.plugins.results.map((r) => ({
    name: r.manifest?.name, error: r.error,
  })));
  report.plugins = plugins;
  await check("plugin discovery", async () => {
    assert.ok(plugins.every((p) => !p.error), JSON.stringify(plugins));
    assert.deepEqual(plugins.map((p) => p.name).sort(), [...expectedPlugins].sort(),
      "The webview must load exactly the UI plugins reported by this mode's server");
    const problems = await frame.evaluate(() => window.__specEditor.plugins.slotProblems);
    assert.deepEqual(problems, [], "Plugin registrations must be valid");
  });

  report.registered = await frame.evaluate(() => [...window.__specEditor.api.getRegisteredViewIds()]);
  report.opened = [];
  const open = async (id, click) => {
    await check(id, async () => {
      await click();
      await frame.waitForFunction((viewId) => {
        const center = document.querySelector(".panel-center");
        const content = center?.querySelector(":scope > .page-content");
        return center?.getAttribute("data-view-id") === viewId
          && content?.children.length > 0
          && (center.querySelector('.diagram-terminal-error')
            || !center.querySelector('.loading-state:not(.loading-state--timeout), [data-testid="view-pending"]'));
      }, id, { timeout: 30_000 });
      const center = frame.locator(".panel-center");
      if (id === "diagram") {
        // @implements COM-2080 — settle_diagram_view has one bounded outcome.
        await frame.waitForFunction(() => ["drawn", "empty", "error"].includes(
          document.querySelector(".diagram-area")?.getAttribute("data-diagram-state")), null, { timeout: 6500 });
        report.diagramState = await frame.locator(".diagram-area").getAttribute("data-diagram-state");
        assert.notEqual(report.diagramState, "error", "settle_diagram_view must draw or show the empty state");
        const terminal = report.diagramState === "drawn"
          ? frame.locator(".diagram-area svg") : frame.locator(".diagram-empty-state[role='status']");
        await terminal.first().waitFor({ state: "visible" });
        await screenshot("settle_diagram_view");
        // No periodic check should mutate the outcome or add more terminal UI.
        await frame.waitForTimeout(1100);
        assert.equal(await frame.locator(".diagram-area").getAttribute("data-diagram-state"), report.diagramState);
        console.log(`settle_diagram_view passed: ${report.diagramState}`);
      }
      // Allow mount effects to start their requests before checking the final
      // content. Continue recording console events throughout these waits.
      await frame.waitForTimeout(500);
      if (true) {
        await frame.waitForFunction(() => !document.querySelector('.panel-center .loading-state:not(.loading-state--timeout)'), null, { timeout: 30_000 });
      }
      const broken = center.locator('[data-testid="plugin-view-error"], [data-testid="plugin-load-error"], [data-testid="loading-timeout"], .error-banner, .error-state');
      if (true) {
        assert.equal(await broken.count(), 0, `Section failed: ${await broken.allTextContents()}`);
      }
      await center.locator(":scope > .page-content > *:visible").first().waitFor({ state: "visible", timeout: 10_000 });
      const notices = frame.locator('.plugin-load-notices .plugin-load-notice:visible, [role="alert"]:visible');
      assert.equal(await notices.count(), 0, `Webview error: ${await notices.allTextContents()}`);
      await screenshot(id);
      report.opened.push(id);
      console.log(`  opened ${id}`);
    });
  };

  await open("inbox", () => frame.getByTestId("axis-inbox-tile").click());
  // Column 3 is rebuilt whenever time/media change. Discover it afresh for
  // EVERY pair; a single initial DOM snapshot misses most plugin sections.
  const times = await frame.locator('button[data-axis-column="1"]').evaluateAll((cells) => cells.map((c) => c.dataset.axisId));
  for (const time of times) {
    await check(`time ${time}`, async () => {
      await frame.getByTestId(`axis-time-${time}`).click();
      await frame.waitForFunction((t) => document.querySelector(`[data-testid="axis-time-${t}"]`)?.getAttribute("aria-selected") === "true", time);
      const media = await frame.locator('button[data-axis-column="2"]').evaluateAll((cells) => cells.map((c) => c.dataset.axisId));
      for (const medium of media) {
        await check(`${time}/${medium}`, async () => {
          await frame.getByTestId(`axis-media-${medium}`).click();
          await frame.waitForFunction((m) => document.querySelector(`[data-testid="axis-media-${m}"]`)?.getAttribute("aria-selected") === "true", medium);
          const ids = await frame.locator('button[data-axis-column="3"]').evaluateAll((cells) => cells.map((c) => c.dataset.axisId));
          assert.ok(ids.length > 0, `No views in ${time}/${medium}`);
          for (const id of ids) {
            await open(id, async () => {
              const cell = frame.getByTestId(`axis-view-${id}`);
              await cell.click();
              await frame.waitForFunction((viewId) => document.querySelector(`[data-testid="axis-view-${viewId}"]`)?.getAttribute("aria-selected") === "true", id);
            });
          }
        });
      }
    });
  }
  await check("menu coverage", async () => assertCoverage(report.registered, report.opened));
  assert.deepEqual(failures, [], `Failed sections:\n${failures.join("\n")}`);
}

module.exports = { assertCoverage, consoleGuard, smokeSections };
