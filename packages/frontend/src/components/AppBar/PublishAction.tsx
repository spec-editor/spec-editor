"use client";

import { useState } from "react";
import { createPortal } from "react-dom";
import { AccessibleModal } from "@/components/ui/AccessibleModal";
import { getMcpBaseUrl } from "@/mcp/McpClient";

export interface PublishResult {
  ok: boolean;
  url?: string;
  error?: string;
}

// @implements COM-3232
export async function trigger_web_publish(
  payload: { endpoint?: string; repo_url?: string } = {},
): Promise<PublishResult> {
  const base = getMcpBaseUrl();
  const target = base && base !== "/api" ? `${base}/api/publish` : "/api/publish";
  const response = await fetch(target, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  let data: Record<string, unknown> = {};
  try {
    const parsed: unknown = await response.json();
    if (parsed && typeof parsed === "object") {
      data = parsed as Record<string, unknown>;
    }
  } catch {
    data = {};
  }
  if (!response.ok || data.ok === false) {
    return {
      ok: false,
      error: typeof data.error === "string" && data.error ? data.error : `HTTP ${response.status}`,
    };
  }
  const liveUrl = typeof data.url === "string" ? data.url.trim() : "";
  if (!liveUrl) {
    return { ok: false, error: "missing_live_url" };
  }
  return { ok: true, url: liveUrl };
}

export interface PublishActionProps {
  onPublished?: (snapshotId: string, liveUrl: string) => void;
}

function extractSnapshotId(liveUrl: string): string {
  try {
    const parsed = new URL(liveUrl);
    const segments = parsed.pathname.split("/").filter(Boolean);
    return segments[segments.length - 1] ?? liveUrl;
  } catch {
    const segments = liveUrl.split("/").filter(Boolean);
    return segments[segments.length - 1] ?? liveUrl;
  }
}

// @implements COM-3232
export function PublishAction(props: PublishActionProps = {}) {
  const { onPublished } = props;
  const [busy, setBusy] = useState(false);
  const [liveUrl, setLiveUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const onClick = async () => {
    setBusy(true);
    setError(null);
    setLiveUrl(null);
    setCopied(false);
    try {
      const result = await trigger_web_publish();
      if (result.ok && result.url) {
        setLiveUrl(result.url);
        onPublished?.(extractSnapshotId(result.url), result.url);
      } else {
        setError(result.error ?? "publish_failed");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "publish_failed");
    } finally {
      setBusy(false);
    }
  };

  const onClose = () => {
    setLiveUrl(null);
    setError(null);
    setCopied(false);
  };

  const onCopy = async () => {
    if (!liveUrl) return;
    try {
      await navigator.clipboard.writeText(liveUrl);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };

  const modalOpen = Boolean(liveUrl || error);

  return (
    <span className="publish-action" data-spec-id="COM-3232" data-testid="publish-action">
      <button
        type="button"
        className="toolbar-btn"
        data-testid="publish-action-button"
        disabled={busy}
        data-tip="Export a sanitized snapshot and share a live link."
        onClick={onClick}
      >
        {busy ? "Sharing…" : "Share"}
      </button>
      {modalOpen &&
        typeof document !== "undefined" &&
        createPortal(
          <AccessibleModal labelledBy="share-model-modal-title" onDismiss={onClose}>
            <div style={{ padding: "4px 2px", minWidth: "340px", maxWidth: "480px" }}>
              <h2 id="share-model-modal-title" style={{ margin: "0 0 10px", fontSize: "1.05rem" }}>
                {liveUrl ? "Share model link" : "Share failed"}
              </h2>
              {liveUrl && (
                <>
                  <p style={{ margin: "0 0 10px", fontSize: "0.86rem", opacity: 0.85 }}>
                    7-day read-only link with live Figma-style team cursors.
                  </p>
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: "8px",
                      padding: "8px 10px",
                      borderRadius: "6px",
                      border: "1px solid var(--border, #cbd5e1)",
                      background: "var(--surface-2, rgba(148,163,184,0.12))",
                      marginBottom: "14px",
                      overflow: "hidden",
                    }}
                  >
                    <a
                      className="publish-action-link"
                      data-testid="publish-action-link"
                      href={liveUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      style={{
                        flex: 1,
                        minWidth: 0,
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                        fontSize: "0.86rem",
                      }}
                    >
                      {liveUrl}
                    </a>
                    <button
                      type="button"
                      className="toolbar-btn"
                      data-testid="publish-copy-button"
                      onClick={onCopy}
                      style={{ flexShrink: 0 }}
                    >
                      {copied ? "Copied!" : "Copy link"}
                    </button>
                  </div>
                </>
              )}
              {error && (
                <p
                  className="publish-action-error"
                  role="alert"
                  data-testid="publish-action-error"
                  style={{ margin: "0 0 14px", fontSize: "0.88rem" }}
                >
                  {error}
                </p>
              )}
              <div style={{ display: "flex", justifyContent: "flex-end" }}>
                <button
                  type="button"
                  className="toolbar-btn"
                  data-testid="publish-modal-close"
                  onClick={onClose}
                >
                  Close
                </button>
              </div>
            </div>
          </AccessibleModal>,
          document.body,
        )}
    </span>
  );
}
