/**
 * @implements REQ-081
 * @implements REQ-063
 *
 * Every `dash*Tip` key a dashboard component reads through `uiText`, and every
 * one an e2e spec asks for, is a string entry of `ui-presentation.json`.
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import config from "../ui-presentation.json";

const SRC = resolve(__dirname, "../..");
const FILES = [
  resolve(SRC, "views/element/AspectDashboard.tsx"),
  resolve(SRC, "components/ValidationPanel.tsx"),
  resolve(SRC, "../../e2e/tests/s62-dashboard-header-tooltips.spec.ts"),
];

function tipKeys(file: string): string[] {
  const text = readFileSync(file, "utf8");
  return [...new Set([...text.matchAll(/["'](dash\w*Tip)["']/g)].map((m) => m[1]))];
}

describe("dashboard tooltip catalog keys", () => {
  for (const file of FILES) {
    it(`every dash*Tip key in ${file.split("/").pop()} exists in the catalog`, () => {
      const keys = tipKeys(file);
      expect(keys.length).toBeGreaterThan(0);
      const catalog = Object.values(config as Record<string, unknown>).reduce<Record<string, unknown>>(
        (acc, v) => (v && typeof v === "object" ? { ...acc, ...(v as object) } : acc),
        {},
      );
      for (const key of keys) {
        expect(typeof catalog[key], `ui-presentation.json has no string "${key}"`).toBe("string");
      }
    });
  }
});
