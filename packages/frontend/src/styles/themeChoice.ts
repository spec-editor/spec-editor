/**
 * @implements WID-107
 * @implements CON-101
 * @implements CON-102
 *
 * Three-state colour theme choice. Stored per browser in localStorage under
 * `theme` ("light" | "dark"; absent == Default) and applied as `data-theme`
 * on <html>. Default removes the attribute so `prefers-color-scheme` decides.
 * In the VS Code webview, Default instead follows the editor's theme class
 * (`vscode-light` / `vscode-dark` on <body>); Light/Dark override it.
 */
import { useEffect, useState } from "react";

export type ThemeChoice = "default" | "light" | "dark";

export const THEME_STORAGE_KEY = "theme";
export const THEME_ORDER: readonly ThemeChoice[] = ["default", "light", "dark"];
export const THEME_LABELS: Record<ThemeChoice, string> = {
  default: "Default",
  light: "Light",
  dark: "Dark",
};

/** Runs inline in <head> before first paint (see `pages/_document.tsx`). */
export const THEME_INIT_SCRIPT = `(function(){try{var t=localStorage.getItem("${THEME_STORAGE_KEY}");if(t==="light"||t==="dark")document.documentElement.setAttribute("data-theme",t);}catch(e){}})();`;

export function readThemeChoice(): ThemeChoice {
  try {
    const t = localStorage.getItem(THEME_STORAGE_KEY);
    return t === "light" || t === "dark" ? t : "default";
  } catch {
    return "default";
  }
}

export function nextThemeChoice(c: ThemeChoice): ThemeChoice {
  return THEME_ORDER[(THEME_ORDER.indexOf(c) + 1) % THEME_ORDER.length];
}

function editorTheme(): "light" | "dark" | null {
  const cl = document.body?.classList;
  if (!cl) return null;
  if (cl.contains("vscode-light")) return "light";
  if (cl.contains("vscode-dark") || cl.contains("vscode-high-contrast")) return "dark";
  return null;
}

export function applyThemeChoice(choice: ThemeChoice): void {
  const root = document.documentElement;
  const effective = choice === "default" ? editorTheme() : choice;
  if (effective) root.setAttribute("data-theme", effective);
  else root.removeAttribute("data-theme");
  try {
    if (choice === "default") localStorage.removeItem(THEME_STORAGE_KEY);
    else localStorage.setItem(THEME_STORAGE_KEY, choice);
  } catch {
    /* storage unavailable: choice applies for this page only */
  }
}

/** Re-applies Default when the VS Code theme class on <body> changes. */
export function watchEditorTheme(getChoice: () => ThemeChoice): () => void {
  if (typeof MutationObserver === "undefined" || !document.body) return () => {};
  const mo = new MutationObserver(() => {
    if (getChoice() === "default") applyThemeChoice("default");
  });
  mo.observe(document.body, { attributes: true, attributeFilter: ["class"] });
  return () => mo.disconnect();
}

/** Counter that changes whenever the effective colour theme changes, so SVG
 * renderers can list it as a dependency and re-render from the CSS variables. */
export function useThemeVersion(): number {
  const [v, setV] = useState(0);
  useEffect(() => {
    const bump = () => setV((n) => n + 1);
    const mo = new MutationObserver(bump);
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    const mq = window.matchMedia?.("(prefers-color-scheme: dark)");
    mq?.addEventListener?.("change", bump);
    return () => {
      mo.disconnect();
      mq?.removeEventListener?.("change", bump);
    };
  }, []);
  return v;
}
