import { useCallback, useEffect, useState, type ReactNode } from "react";
import { BreakpointTrigger } from "./breakpoints/BreakpointTrigger";
import { CaptureOverlay } from "./breakpoints/CaptureOverlay";

/**
 * Web UI shell. The breakpoint trigger and capture overlay are rendered once here,
 * above the view router (`children`), so they survive view/tab switches. Both are
 * absent from the DOM unless `breakpointsReady` (the initBreakpoints() result) is true.
 *
 * The shell root is the SCR-006 screen node (REQ-006), so WID-031 nests inside it.
 *
 * @implements WID-031
 * @implements REQ-006
 */
export function App({ breakpointsReady, children }: { breakpointsReady: Promise<boolean>; children?: ReactNode }) {
  const [enabled, setEnabled] = useState(false);
  const [capturing, setCapturing] = useState(false);

  useEffect(() => {
    let alive = true;
    breakpointsReady.then(
      (ok) => alive && setEnabled(ok === true),
      () => alive && setEnabled(false),
    );
    return () => {
      alive = false;
    };
  }, [breakpointsReady]);

  const toggleCapture = useCallback(() => setCapturing((c) => !c), []);
  const exitCapture = useCallback(() => setCapturing(false), []);

  return (
    <div className="app-shell" data-spec-id="SCR-006">
      {enabled && <BreakpointTrigger active={capturing} onToggle={toggleCapture} />}
      {enabled && capturing && <CaptureOverlay onExit={exitCapture} />}
      {children}
    </div>
  );
}
