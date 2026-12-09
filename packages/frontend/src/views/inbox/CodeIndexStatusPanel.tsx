"use client";

/**
 * views/inbox/CodeIndexStatusPanel.tsx — the Ops section's semantic code index
 * status, rendered off the `code_index_status` system command (COM-393): age
 * of the last successful build, chunk count, embeddings size, the running
 * build with its progress and the last build result. A stale index is shown
 * in a visibly different state from a fresh one.
 *
 * @implements COM-393
 */
import { useCallback, useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { uiText } from "@/config/uiPresentation";

interface CodeIndexStatus {
  status: string;
  message?: string;
  built_at: number | null;
  age_seconds: number | null;
  chunks: number | null;
  embeddings_bytes: number;
  building: boolean;
  progress: unknown;
  last_result: { success: boolean; error?: string | null; finished_at?: number | null } | null;
  stale: boolean;
}

function formatAge(seconds: number | null): string {
  if (seconds === null) return uiText("indexNeverBuilt");
  if (seconds < 3600) return uiText("indexAgeMin", { n: Math.floor(seconds / 60) });
  if (seconds < 86400) return uiText("indexAgeHour", { n: Math.floor(seconds / 3600) });
  return uiText("indexAgeDay", { n: Math.floor(seconds / 86400) });
}

function formatProgress(progress: unknown): string {
  if (typeof progress === "number") return `${Math.round(progress <= 1 ? progress * 100 : progress)}%`;
  if (progress && typeof progress === "object") {
    const p = progress as { done?: number; total?: number };
    if (typeof p.done === "number" && typeof p.total === "number") return `${p.done} / ${p.total}`;
  }
  return progress == null ? "" : String(progress);
}

export function CodeIndexStatusPanel() {
  const mcp = useMcp();
  const [data, setData] = useState<CodeIndexStatus | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await mcp.callToolJson<CodeIndexStatus>("spec_editor_system", {
        command: "code_index_status",
      });
      if (result.status !== "ok") throw new Error(result.message ?? "Failed to load index status");
      setData(result);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to load index status");
      setData(null);
    } finally {
      setLoading(false);
    }
  }, [mcp]);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <div
      className="code-index-status-panel"
     
      data-testid="code-index-status-panel"
      data-stale={data ? String(data.stale) : undefined}
    >
      <h4>{uiText("indexTitle")}</h4>
      {loading && <LoadingState message={uiText("indexLoading")} source="code_index_status" onRetry={() => void load()} />}
      {error && <ErrorBanner message={error} onRetry={() => void load()} />}
      {data && !loading && (
        <ul>
          <li
            data-testid="code-index-freshness"
            style={data.stale ? { color: "var(--host-stale)", fontWeight: 600 } : undefined}
          >
            {data.stale ? uiText("indexStale") : uiText("indexFresh")} · {formatAge(data.age_seconds)}
          </li>
          <li data-testid="code-index-chunks">{uiText("indexChunks")}: {data.chunks ?? "—"}</li>
          <li data-testid="code-index-size">{uiText("indexEmbeddings")}: {(data.embeddings_bytes / 1048576).toFixed(2)} MB</li>
          {data.building && (
            <li data-testid="code-index-building">{uiText("indexBuilding")} {formatProgress(data.progress)}</li>
          )}
          {data.last_result && !data.last_result.success && (
            <li data-testid="code-index-error">{uiText("indexLastFailed")}: {data.last_result.error ?? uiText("sessionError")}</li>
          )}
        </ul>
      )}
    </div>
  );
}
