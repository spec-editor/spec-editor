"use client";

/**
 * @implements WID-107
 * @implements CON-101
 * @implements CON-102
 *
 * One compact icon button cycling Default -> Light -> Dark. The hint holds only
 * the build data (REQ-219), no theme name. Storage/apply logic: `styles/themeChoice.ts`.
 */
import { useEffect, useRef, useState } from "react";
import { buildHint } from "./BuildRevision";
import {
  THEME_LABELS,
  applyThemeChoice,
  nextThemeChoice,
  readThemeChoice,
  watchEditorTheme,
  type ThemeChoice,
} from "@/styles/themeChoice";

const ICONS: Record<ThemeChoice, string> = { default: "◐", light: "☀", dark: "☾" };

export function ThemeSwitch() {
  const [choice, setChoice] = useState<ThemeChoice>("default");
  const choiceRef = useRef<ThemeChoice>("default");

  useEffect(() => {
    const stored = readThemeChoice();
    choiceRef.current = stored;
    setChoice(stored);
    if (stored === "default") applyThemeChoice("default");
    return watchEditorTheme(() => choiceRef.current);
  }, []);

  const onClick = () => {
    const next = nextThemeChoice(choice);
    choiceRef.current = next;
    setChoice(next);
    applyThemeChoice(next);
  };

  return (
    <button
      type="button"
      className="toolbar-btn appbar-theme-switch"
      data-spec-id="WID-107"
      data-testid="theme-switch"
      data-theme-choice={choice}
      aria-label={`Colour theme: ${THEME_LABELS[choice]}`}
      data-tip={buildHint()}
      title={buildHint()}
      onClick={onClick}
    >
      {ICONS[choice]}
    </button>
  );
}
