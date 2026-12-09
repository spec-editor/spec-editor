import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import ts from "typescript";
import { afterEach, describe, expect, it } from "vitest";

const config = readFileSync(new URL("../../tsconfig.json", import.meta.url), "utf8");
const copies: string[] = [];

afterEach(() => {
  for (const copy of copies.splice(0)) rmSync(copy, { recursive: true, force: true });
});

function typecheck(source: string, options: {
  files?: Record<string, string>;
  scope?: { include: string[]; exclude: string[] };
} = {}) {
  const copy = mkdtempSync(path.join(tmpdir(), "frontend-build-scope-"));
  copies.push(copy);
  const frontend = path.join(copy, "packages/frontend");
  const write = (relative: string, text: string) => {
    const file = path.join(frontend, relative);
    mkdirSync(path.dirname(file), { recursive: true });
    writeFileSync(file, text);
  };
  write("tsconfig.json", config);
  write("next-env.d.ts", "");
  write("src/pages/index.ts", source);
  // A clean verify copy need not contain the demo kit's generated declarations.
  write("../e2e/tests/helpers.ts", 'import type { Film } from "@spec-editor/e2e-kit";\nexport type Capture = Film;\n');
  write("e2e/inbox-layout.spec.ts", 'import type { Capture } from "../../e2e/tests/helpers";\n');
  // Export/build artifacts must not add roots to Next's typecheck either.
  write("tmp/verify/inbox-layout.spec.ts", 'import type { Capture } from "../../../e2e/tests/helpers";\n');
  for (const [relative, text] of Object.entries(options.files ?? {})) write(relative, text);

  const loaded = ts.readConfigFile(path.join(frontend, "tsconfig.json"), ts.sys.readFile);
  const parsed = ts.parseJsonConfigFileContent({ ...loaded.config, ...options.scope }, ts.sys, frontend);
  const program = ts.createProgram(parsed.fileNames, { ...parsed.options, incremental: false });
  return { program, diagnostics: [...parsed.errors, ...ts.getPreEmitDiagnostics(program)] };
}

// @implements COM-2057 -- keep test-only Atlas imports out of static exports.
describe("frontend build typecheck scope", () => {
  it("reproduces the missing demo-kit declarations with package-wide roots", () => {
    const { diagnostics } = typecheck('export const title: string = "Spec Editor";\n', {
      scope: { include: ["**/*.ts", "**/*.tsx"], exclude: ["node_modules"] },
    });
    expect(diagnostics).toEqual([
      expect.objectContaining({
        code: 2307,
        messageText: expect.stringContaining("@spec-editor/e2e-kit"),
        file: expect.objectContaining({ fileName: expect.stringMatching(/e2e[/\\]tests[/\\]helpers\.ts$/) }),
      }),
    ]);
  });

  it("typechecks a clean copy without importing the E2E demo kit", () => {
    const { program, diagnostics } = typecheck('export const title: string = "Spec Editor";\n');
    expect(diagnostics.map((diagnostic) => ts.flattenDiagnosticMessageText(diagnostic.messageText, "\n"))).toEqual([]);
    expect(program.getSourceFiles().some((file) => /[/\\]e2e[/\\]/.test(file.fileName))).toBe(false);
  });

  it("excludes test-only Atlas imports when the plugin has no React dependencies", () => {
    const files = {
      "src/__tests__/atlas.test.ts": 'import "../../../../plugins/atlas/src/editing/controller";\n',
      "../../plugins/atlas/src/editing/controller.tsx": 'import { useState } from "react";\nexport const state = useState;\n',
    };
    const source = 'export const title: string = "Spec Editor";\n';
    const unscoped = typecheck(source, {
      files,
      scope: { include: ["src/**/*.ts", "src/**/*.tsx"], exclude: ["node_modules"] },
    });
    expect(unscoped.diagnostics).toEqual([
      expect.objectContaining({
        code: 2307,
        messageText: expect.stringContaining("react"),
        file: expect.objectContaining({ fileName: expect.stringMatching(/atlas[/\\]src[/\\]editing[/\\]controller\.tsx$/) }),
      }),
    ]);
    const { program, diagnostics } = typecheck(source, { files });
    expect(diagnostics).toEqual([]);
    expect(program.getSourceFiles().some((file) => /[/\\]plugins[/\\]atlas[/\\]/.test(file.fileName))).toBe(false);
  });

  it("still reports type errors in application sources", () => {
    const { diagnostics } = typecheck("export const title: string = 42;\n");
    expect(diagnostics.map((diagnostic) => diagnostic.code)).toEqual([2322]);
    expect(diagnostics[0].file?.fileName).toMatch(/src[/\\]pages[/\\]index\.ts$/);
  });

  it("still checks application TSX while excluding unit tests and the Vitest configuration", () => {
    const { diagnostics } = typecheck('export const title: string = "Spec Editor";\n', {
      files: {
        "src/components/Panel.tsx": "export const label: string = 42;\n",
        "src/__tests__/panel.test.ts": "export const label: string = 42;\n",
        "vitest.config.ts": "export const label: string = 42;\n",
      },
    });
    expect(diagnostics.map((diagnostic) => diagnostic.code)).toEqual([2322]);
    expect(diagnostics[0].file?.fileName).toMatch(/src[/\\]components[/\\]Panel\.tsx$/);
  });
});
