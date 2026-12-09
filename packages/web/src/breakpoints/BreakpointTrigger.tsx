import { useEffect } from "react";

/** Hotkey that toggles capture mode, same as clicking the trigger: Ctrl/Cmd+Shift+B. */
export function isCaptureHotkey(e: KeyboardEvent): boolean {
  return (e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "b";
}

/**
 * Persistent breakpoint trigger (floating bottom-right widget WID-022 + hotkey) that toggles capture mode.
 * Mounted once by the shell (App.tsx), only when initBreakpoints() resolved true.
 *
 * @implements WID-031
 */
export function BreakpointTrigger({ active, onToggle }: { active: boolean; onToggle: () => void }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!isCaptureHotkey(e)) return;
      e.preventDefault();
      onToggle();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onToggle]);

  return (
    <button
      type="button"
      data-spec-id="WID-031"
      aria-pressed={active}
      title="Capture breakpoint (Ctrl+Shift+B)"
      onClick={onToggle}
      style={{ position: "fixed", right: 16, bottom: 16, zIndex: 10001 }}
    >
      {active ? "Exit capture" : "Breakpoint"}
    </button>
  );
}
