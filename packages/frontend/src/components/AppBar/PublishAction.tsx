"use client";

import { useEffect, useRef, useState, type CSSProperties } from "react";
import { createPortal } from "react-dom";
import { AccessibleModal } from "@/components/ui/AccessibleModal";
import { getMcpBaseUrl } from "@/mcp/McpClient";

export interface PublishResult {
  ok: boolean;
  url?: string;
  snapshotId?: string;
  canUnpublish?: boolean;
  error?: string;
}

export interface UnpublishResult {
  ok: boolean;
  snapshotId?: string;
  error?: string;
}

export interface PublishStatusResult {
  ok: boolean;
  published: {
    snapshotId: string;
    url: string;
    expiresAt?: string;
    canUnpublish: boolean;
  } | null;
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
  const snapshotId =
    typeof data.snapshot_id === "string" && data.snapshot_id.trim()
      ? data.snapshot_id.trim()
      : undefined;
  const canUnpublish = data.can_unpublish === true;
  return {
    ok: true,
    url: liveUrl,
    ...(snapshotId ? { snapshotId } : {}),
    ...(canUnpublish ? { canUnpublish: true } : {}),
  };
}

// @implements COM-3232
export async function trigger_web_unpublish(snapshotId?: string): Promise<UnpublishResult> {
  const base = getMcpBaseUrl();
  const target = base && base !== "/api" ? `${base}/api/unpublish` : "/api/unpublish";
  const body = snapshotId ? JSON.stringify({ snapshot_id: snapshotId }) : "{}";
  const response = await fetch(target, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body,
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
  const removedId =
    typeof data.snapshot_id === "string" && data.snapshot_id.trim()
      ? data.snapshot_id.trim()
      : snapshotId;
  return { ok: true, ...(removedId ? { snapshotId: removedId } : {}) };
}

// @implements COM-3232
export async function fetch_publish_status(): Promise<PublishStatusResult> {
  const base = getMcpBaseUrl();
  const target = base && base !== "/api" ? `${base}/api/publish/status` : "/api/publish/status";
  try {
    const response = await fetch(target, { method: "GET" });
    if (!response.ok) return { ok: false, published: null };
    const parsed = (await response.json()) as {
      ok?: boolean;
      published?: {
        snapshot_id?: string;
        url?: string;
        expires_at?: string | null;
        can_unpublish?: boolean;
      } | null;
    };
    const p = parsed.published;
    if (!p || !p.snapshot_id || !p.url) return { ok: true, published: null };
    return {
      ok: true,
      published: {
        snapshotId: p.snapshot_id,
        url: p.url,
        ...(p.expires_at ? { expiresAt: p.expires_at } : {}),
        canUnpublish: Boolean(p.can_unpublish),
      },
    };
  } catch {
    return { ok: false, published: null };
  }
}

// @implements COM-3232
export async function fetch_publish_progress(): Promise<{
  active: boolean;
  percent: number;
  stage: string;
} | null> {
  const base = getMcpBaseUrl();
  const target = base && base !== "/api" ? `${base}/api/publish/progress` : "/api/publish/progress";
  try {
    const response = await fetch(target, { method: "GET" });
    if (!response.ok) return null;
    const parsed = (await response.json()) as {
      ok?: boolean;
      active?: boolean;
      percent?: number;
      stage?: string;
    };
    if (typeof parsed.percent !== "number") return null;
    return {
      active: Boolean(parsed.active),
      percent: Math.max(0, Math.min(100, Math.round(parsed.percent))),
      stage: typeof parsed.stage === "string" ? parsed.stage : "idle",
    };
  } catch {
    return null;
  }
}

export interface PublishActionProps {
  onPublished?: (snapshotId: string, liveUrl: string) => void;
  onUnpublished?: () => void;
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
  const { onPublished, onUnpublished } = props;
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<number | null>(null);
  const [unpublishing, setUnpublishing] = useState(false);
  const [modalOpen, setModalOpen] = useState(false);
  const [liveUrl, setLiveUrl] = useState<string | null>(null);
  const [snapshotId, setSnapshotId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const onPublishedRef = useRef(onPublished);
  onPublishedRef.current = onPublished;

  useEffect(() => {
    let cancelled = false;
    fetch_publish_status().then((res) => {
      if (cancelled || !res.ok || !res.published) return;
      setLiveUrl(res.published.url);
      setSnapshotId(res.published.snapshotId);
      onPublishedRef.current?.(res.published.snapshotId, res.published.url);
    });
    return () => {
      cancelled = true;
    };
  }, []);

  const isSharing = Boolean(liveUrl);

  const onClick = async () => {
    setError(null);
    setNotice(null);
    setCopied(false);
    // Do not create duplicate snapshots when an active link already exists.
    if (liveUrl) {
      setModalOpen(true);
      return;
    }
    setBusy(true);
    setProgress(1);
    const timer = window.setInterval(() => {
      void fetch_publish_progress().then((state) => {
        if (!state) return;
        setProgress((prev) => {
          const current = prev ?? 0;
          if (state.stage === "uploading" && state.percent >= 82 && current >= 82 && current < 95) {
            return current + 1;
          }
          return Math.max(current, Math.min(99, state.percent));
        });
      });
    }, 300);
    try {
      const result = await trigger_web_publish();
      if (result.ok && result.url) {
        const sid = result.snapshotId ?? extractSnapshotId(result.url);
        setLiveUrl(result.url);
        setSnapshotId(sid);
        setModalOpen(true);
        onPublished?.(sid, result.url);
      } else {
        setError(result.error ?? "publish_failed");
        setModalOpen(true);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "publish_failed");
      setModalOpen(true);
    } finally {
      window.clearInterval(timer);
      setProgress(null);
      setBusy(false);
    }
  };

  const onUnpublish = async () => {
    setUnpublishing(true);
    setError(null);
    setNotice(null);
    try {
      const result = await trigger_web_unpublish(snapshotId ?? undefined);
      if (result.ok) {
        setLiveUrl(null);
        setSnapshotId(null);
        setCopied(false);
        setNotice("Snapshot unpublished. The shared link is no longer active.");
        setModalOpen(true);
        onUnpublished?.();
      } else {
        setError(result.error ?? "unpublish_failed");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "unpublish_failed");
    } finally {
      setUnpublishing(false);
    }
  };

  const onClose = () => {
    setModalOpen(false);
    setError(null);
    setNotice(null);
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

  return (
    <span className="publish-action" data-spec-id="COM-3232" data-testid="publish-action">
      <button
        type="button"
        className={
          busy
            ? "toolbar-btn publish-action-busy"
            : isSharing
              ? "toolbar-btn publish-action-sharing"
              : "toolbar-btn"
        }
        style={
          busy && progress !== null
            ? ({ "--publish-progress": `${progress}%` } as CSSProperties)
            : undefined
        }
        data-testid="publish-action-button"
        data-sharing={isSharing ? "true" : "false"}
        data-progress={busy && progress !== null ? String(progress) : undefined}
        disabled={busy}
        data-tip={
          isSharing
            ? "Model is currently shared. Click to view link or unpublish."
            : "Export a sanitized snapshot and share a live link."
        }
        onClick={onClick}
      >
        {busy
          ? progress !== null && progress > 0
            ? `Sharing ${progress}%`
            : "Sharing…"
          : isSharing
            ? "Sharing"
            : "Share"}
      </button>
      {modalOpen &&
        typeof document !== "undefined" &&
        createPortal(
          <AccessibleModal labelledBy="share-model-modal-title" onDismiss={onClose}>
            <div style={{ padding: "4px 2px", minWidth: "340px", maxWidth: "480px" }}>
              <h2 id="share-model-modal-title" style={{ margin: "0 0 10px", fontSize: "1.05rem" }}>
                {liveUrl ? "Share model link" : notice ? "Link unpublished" : "Share failed"}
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
                      border: "1px solid var(--border)",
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
              {notice && (
                <p
                  role="status"
                  data-testid="publish-action-notice"
                  style={{ margin: "0 0 14px", fontSize: "0.88rem" }}
                >
                  {notice}
                </p>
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
              <div style={{ display: "flex", justifyContent: liveUrl ? "space-between" : "flex-end", gap: "8px" }}>
                {liveUrl && (
                  <button
                    type="button"
                    className="toolbar-btn"
                    data-testid="publish-unpublish-button"
                    disabled={unpublishing}
                    onClick={onUnpublish}
                    style={{ color: "var(--status-fail, var(--text))" }}
                  >
                    {unpublishing ? "Unpublishing…" : "Unpublish"}
                  </button>
                )}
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
