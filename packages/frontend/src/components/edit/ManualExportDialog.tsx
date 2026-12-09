"use client";

import { useEffect, useState } from "react";
import { getMcpBaseUrl } from "@/mcp/McpClient";

export type ManualFormat = "md" | "html" | "pdf";

export interface ManualExportDialogProps {
  /** A detailed scenario or an interface section. */
  scope: string;
  onClose: () => void;
}

/**
 * «Export → User manual» on a scenario or a section: format (md, html, pdf)
 * and the screenshots option; posts to the same export the CLI
 * `spec-editor export manual` runs and saves the returned file.
 *
 * @implements WID-118
 */
export function ManualExportDialog({ scope, onClose }: ManualExportDialogProps) {
  const [format, setFormat] = useState<ManualFormat>("html");
  const [screenshots, setScreenshots] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (!busy && e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [busy, onClose]);

  async function run() {
    const base = getMcpBaseUrl();
    if (base === null) {
      setError("Export is not available in this host.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(`${base}/export/manual`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ scope, format, screenshots }),
      });
      if (!res.ok) {
        const body = (await res.json().catch(() => ({}))) as { error?: string };
        throw new Error(body.error || `export failed (${res.status})`);
      }
      const url = URL.createObjectURL(await res.blob());
      const a = document.createElement("a");
      a.href = url;
      a.download = `manual-${scope}.${format}`;
      a.click();
      URL.revokeObjectURL(url);
      onClose();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "export failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="edit-confirm-overlay" onClick={() => !busy && onClose()} role="presentation">
      <div
        className="edit-confirm-dialog"
        data-spec-id="WID-118"
        data-testid="manual-export-dialog"
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-label="Export → User manual"
      >
        <div className="edit-confirm-title">Export → User manual</div>
        <div className="edit-confirm-message">
          <p><code>{scope}</code></p>
          <fieldset disabled={busy}>
            <legend>Format</legend>
            {(["md", "html", "pdf"] as const).map((f) => (
              <label key={f} style={{ marginRight: 12 }}>
                <input
                  type="radio"
                  name="manual-format"
                  value={f}
                  checked={format === f}
                  onChange={() => setFormat(f)}
                  data-testid={`manual-export-format-${f}`}
                />{" "}
                {f}
              </label>
            ))}
          </fieldset>
          <label>
            <input
              type="checkbox"
              checked={screenshots}
              disabled={busy}
              onChange={(e) => setScreenshots(e.target.checked)}
              data-testid="manual-export-screenshots"
            />{" "}
            Screenshots
          </label>
          {error && <div className="edit-form-error-banner" role="alert">{error}</div>}
        </div>
        <div className="edit-confirm-actions">
          <button type="button" className="edit-confirm-btn" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button
            type="button"
            className="edit-confirm-btn edit-confirm-btn-primary"
            onClick={run}
            disabled={busy}
            data-testid="manual-export-run"
          >
            {busy ? "Working…" : "Export"}
          </button>
        </div>
      </div>
    </div>
  );
}
