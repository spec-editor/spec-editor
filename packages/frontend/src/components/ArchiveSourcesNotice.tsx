import { useEffect, useState, type JSX } from "react";
import { getMcpBaseUrl } from "@/mcp/McpClient";

interface ArchivableSourcesResponse {
  count?: number;
  days?: number;
}

/**
 * @implements COM-3229
 * Read-only, dismissible advisory notice shown when deprecated sources older
 * than 7 days are eligible for archiving. Fetches asynchronously from
 * GET /api/model/archivable-sources without blocking initial page render.
 */
export function ArchiveSourcesNotice(): JSX.Element | null {
  const [info, setInfo] = useState<{ count: number; days: number } | null>(null);
  const [dismissed, setDismissed] = useState(false);

  useEffect(() => {
    const base = getMcpBaseUrl();
    if (!base) return;
    let alive = true;
    fetch(`${base}/api/model/archivable-sources`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data: ArchivableSourcesResponse | null) => {
        if (!alive || !data || typeof data.count !== "number" || data.count <= 0) {
          return;
        }
        setInfo({
          count: data.count,
          days: typeof data.days === "number" ? data.days : 7,
        });
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);

  if (dismissed || !info || info.count <= 0) return null;

  const label = info.count === 1 ? "source" : "sources";
  return (
    <div
      role="status"
      className="archive-sources-notice"
      data-spec-id="COM-3229"
      data-testid="archive-sources-notice"
      style={{
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
        gap: "8px",
        padding: "6px 12px",
        fontSize: "12px",
        borderBottom: "1px solid var(--border, #e2e8f0)",
        background: "var(--surface-muted, #f8fafc)",
        color: "var(--text-muted, #475569)",
      }}
    >
      <span>
        {`${info.count} deprecated ${label} older than ${info.days} days can be archived. Run `}
        <code>spec-editor source archive</code>
        {" to archive them."}
      </span>
      <button
        type="button"
        aria-label="Dismiss archive sources notice"
        onClick={() => setDismissed(true)}
        style={{
          background: "transparent",
          border: "none",
          color: "inherit",
          cursor: "pointer",
          fontSize: "14px",
          lineHeight: 1,
          padding: "2px 6px",
        }}
      >
        ×
      </button>
    </div>
  );
}
