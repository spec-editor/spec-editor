"use client";

/**
 * @implements WID-068
 *
 * RemoteControlPanel — the Workspace "remote" tab: a link to the active
 * Claude Code Remote Control session plus a QR code encoding the same URL,
 * for opening the session from another device. `url` (fetched once from the
 * `remote_control_session_url` system command) is the single value the
 * link's `href` and the QR grid are both built from, so the two can never
 * drift apart. claude.ai is never framed here — the link opens in a new tab
 * (`target="_blank"`, `rel="noopener"`), not an iframe, since claude.ai
 * refuses to be embedded and WID-068 forbids it outright. No active session
 * renders an explicit empty state instead of a stale or blank link/QR.
 *
 * @implements CON-020 — the wait for `remote_control_session_url` ends in
 * one of the three finite states: the link+QR, the "no session" empty state,
 * or (past the configured limit) `LoadingState`'s timeout error naming the
 * command, whose retry re-asks in place.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import qrcode from "qrcode-generator";
import { LoadingState } from "@/components/ui";
import { uiText } from "@/config/uiPresentation";
import { useMcp } from "@/mcp/McpContext";

function qrGrid(text: string): boolean[][] {
  const qr = qrcode(0, "M");
  qr.addData(text);
  qr.make();
  const count = qr.getModuleCount();
  const grid: boolean[][] = [];
  for (let row = 0; row < count; row++) {
    const cells: boolean[] = [];
    for (let col = 0; col < count; col++) {
      cells.push(qr.isDark(row, col));
    }
    grid.push(cells);
  }
  return grid;
}

export function RemoteControlPanel() {
  const mcp = useMcp();
  const [url, setUrl] = useState<string | null | undefined>(undefined);
  // CON-020: the retry button re-asks for the session url in place.
  const [reloadNonce, setReloadNonce] = useState(0);
  const retry = useCallback(() => {
    setUrl(undefined);
    setReloadNonce((n) => n + 1);
  }, []);

  useEffect(() => {
    let cancelled = false;
    mcp
      .callToolJson<{ status: string; url: string | null }>("spec_editor_system", {
        command: "remote_control_session_url",
      })
      .then((result) => {
        if (!cancelled) setUrl(result.url);
      })
      .catch(() => {
        if (!cancelled) setUrl(null);
      });
    return () => {
      cancelled = true;
    };
  }, [mcp, reloadNonce]);

  const grid = useMemo(() => (url ? qrGrid(url) : null), [url]);

  if (url === undefined) {
    return (
      <div className="remote-control-panel" data-spec-id="WID-068" data-testid="remote-control-panel">
        <LoadingState
          message={uiText("remoteControlLoading")}
          source={uiText("remoteControlSource")}
          onRetry={retry}
        />
      </div>
    );
  }

  if (!url || !grid) {
    return (
      <div className="remote-control-panel" data-spec-id="WID-068" data-testid="remote-control-panel">
        <div className="remote-control-empty" data-testid="remote-control-empty">
          <p>{uiText("remoteNoSession")}</p>
        </div>
      </div>
    );
  }

  const size = grid.length;

  return (
    <div className="remote-control-panel" data-spec-id="WID-068" data-testid="remote-control-panel">
      <a
        href={url}
        target="_blank"
        rel="noopener"
        className="remote-control-link"
        data-testid="remote-control-link"
      >
        {uiText("remoteOpen")}
      </a>
      <svg
        className="remote-control-qr"
        viewBox={`0 0 ${size} ${size}`}
        role="img"
        aria-label={uiText("remoteQrLabel", { url })}
        data-testid="remote-control-qr"
      >
        <rect width={size} height={size} fill="var(--qr-bg)" />
        {grid.map((row, r) =>
          row.map((dark, c) =>
            dark ? <rect key={`${r}-${c}`} x={c} y={r} width={1} height={1} fill="var(--qr-fg)" /> : null,
          ),
        )}
      </svg>
    </div>
  );
}
