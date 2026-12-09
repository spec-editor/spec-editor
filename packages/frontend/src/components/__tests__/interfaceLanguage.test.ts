/**
 * @implements WID-079
 * @implements REQ-055
 * @implements REQ-072
 * @implements WID-047
 *
 * The tree, the axis switcher and the view card take every label from the
 * language dictionary (`config/ui-presentation.json`): each `uiText("key")`
 * they use exists there and is written in the interface language.
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import config from "@/config/ui-presentation.json";
import { INTERFACE_LANGUAGE, uiText } from "@/config/uiPresentation";

// ViewSwitcher.tsx no longer renders labels: the section tabs are gone (REQ-010).
const SOURCES = ["ElementTree.tsx", "ViewCard.tsx"];
const strings = config.strings as Record<string, string>;

function usedKeys(file: string): string[] {
  const src = readFileSync(resolve(__dirname, "..", file), "utf8");
  return [...src.matchAll(/uiText\(\s*"(\w+)"/g)].map((m) => m[1]);
}

describe("interface language of tree, axis switcher and view card", () => {
  for (const file of SOURCES) {
    it(`${file}: every label key is in the dictionary, in the interface language`, () => {
      const keys = usedKeys(file);
      expect(keys.length).toBeGreaterThan(0);
      for (const key of keys) {
        expect(strings[key], `missing label ${key}`).toBeTruthy();
        const technical = key === "aspectUnknown" || key.startsWith("source");
        if (INTERFACE_LANGUAGE === "ru" && !technical) expect(uiText(key)).toMatch(/[А-Яа-яЁё]/);
      }
    });
  }

  it("ElementTree has no hard-coded caption literals left", () => {
    const src = readFileSync(resolve(__dirname, "..", "ElementTree.tsx"), "utf8");
    expect(src).not.toMatch(/data-tip="/);
    expect(src).not.toMatch(/message="/);
  });

  it("ui-presentation.json has no Cyrillic letters in any value", () => {
    const offenders: string[] = [];
    const walk = (node: unknown, path: string): void => {
      if (typeof node === "string") {
        if (/[А-Яа-яЁё]/.test(node)) offenders.push(`${path}: ${node}`);
      } else if (Array.isArray(node)) {
        node.forEach((v, i) => walk(v, `${path}[${i}]`));
      } else if (node && typeof node === "object") {
        for (const [k, v] of Object.entries(node)) walk(v, path ? `${path}.${k}` : k);
      }
    };
    walk(config, "");
    expect(offenders, `Cyrillic values: ${offenders.join("; ")}`).toEqual([]);
  });
});
