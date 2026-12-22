import type { ReactNode } from "react";

/**
 * Web UI shell root (`SCR-006`).
 *
 * Breakpoint/feedback capture is now owned exclusively by `@spec-editor/sdk-web`
 * (`packages/sdk-web/`) and mounted by the host shell (`BreakpointButton` / SDK).
 *
 * @implements REQ-006
 */
export function App({
  breakpointsReady: _breakpointsReady,
  children,
}: {
  breakpointsReady?: Promise<boolean>;
  children?: ReactNode;
}) {
  return (
    <div className="app-shell" data-spec-id="SCR-006">
      {children}
    </div>
  );
}
