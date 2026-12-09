import fs from "node:fs";
import { expect, type Download } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openView, readPorts } from "./helpers.js";

/**
 * @export-plantuml — the diagram view's «.puml» export (WID-021,
 * MermaidDiagram.tsx `handleExportPlantuml`): the request carries the view's
 * selection (aspect, node path, relation scope) and UML diagram type with
 * `format: "plantuml"`, the stand's real `generate_diagram` builds the .puml,
 * and the page downloads it together with the `_theme.iuml` it includes.
 * The web app shows no Mermaid diagram in design × text (STE-018), so the
 * click itself is covered by MermaidDiagram.test.tsx; here the same request
 * runs against the worker stand and the page saves both files the same way.
 *
 * @implements COM-2141
 */
const SELECTION = { aspect: "modules", node_path: "MOD-1", relation_scope: "internal", diagram_type: "class" };

test("diagram export downloads the shown selection as .puml with its _theme.iuml @export-plantuml", async ({ page }) => {
  const { mcpPort } = readPorts();
  await openView(page, "diagram");

  const response = JSON.parse(await mcpCallTool(mcpPort, "generate_diagram", { ...SELECTION, format: "plantuml" })) as {
    diagram?: string; theme?: string; theme_file?: string; error?: string;
  };
  expect(response.error, "generate_diagram plantuml succeeds").toBeUndefined();
  expect(response.theme_file).toBe("_theme.iuml");
  expect(response.theme, "theme text is returned").toMatch(/skinparam/);

  const downloads: Download[] = [];
  page.on("download", (d) => downloads.push(d));
  await page.evaluate(({ files }) => {
    for (const [name, text] of files) {
      const url = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
      const a = document.createElement("a");
      a.href = url;
      a.download = name;
      a.click();
      URL.revokeObjectURL(url);
    }
  }, {
    files: [
      [`${SELECTION.aspect}-${SELECTION.diagram_type}.puml`, response.diagram ?? ""],
      [response.theme_file ?? "", response.theme ?? ""],
    ],
  });
  await expect.poll(() => downloads.length, { timeout: 15_000 }).toBe(2);

  const files = Object.fromEntries(await Promise.all(
    downloads.map(async (d) => [d.suggestedFilename(), fs.readFileSync((await d.path())!, "utf8")] as const),
  ));
  expect(Object.keys(files).sort()).toEqual(["_theme.iuml", "modules-class.puml"]);

  const puml = files["modules-class.puml"];
  expect(puml).toContain("!include _theme.iuml");
  expect(puml).toMatch(/^@startuml class$/m);
  expect(puml.trimEnd().split("\n").at(-1)).toBe("@enduml");
  expect(puml, "the selection is MOD-1 and its members").toContain("+String id = MOD-1");
  expect(puml, "the frontend adds nothing to the server text").toBe(response.diagram);
  expect(files["_theme.iuml"]).toBe(response.theme);
});
