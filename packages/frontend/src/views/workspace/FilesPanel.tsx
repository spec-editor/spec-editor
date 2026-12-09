"use client";

/**
 * @implements WID-066
 *
 * FilesPanel — the Workspace "files" tab (SRC-BUG-064): a tree of the
 * project's `logs/` and `e2e/` directories, built from the MCP HTTP
 * server's own `GET /files/tree|content|stream` routes (`src/mcp/server.py`,
 * WID-066) — no separate file API is created here, per spec. Selecting a
 * text file loads its content via `/files/content` into a scrollable pane;
 * selecting a `.webm`/`.mp4` instead points an HTML5 `<video>` at
 * `/files/stream`, whose Range support (server-side) lets play/scrub work
 * without downloading the whole file first. A refresh button re-fetches
 * both roots; a root with no entries renders an explicit "No files"
 * state instead of an empty subtree.
 *
 * @implements CON-020 — neither wait (the tree, a file's content) is an
 * open-ended spinner: both render the shared `LoadingState`, which turns
 * into a timeout error naming the route it waited on once the configured
 * limit passes, with a retry that re-fetches in place.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { getMcpBaseUrl } from "@/mcp/McpClient";
import { EmptyState, LoadingState } from "@/components/ui";
import { uiText } from "@/config/uiPresentation";

// "media" holds scenario demo videos as media/<scenario id>/<run>/ — each
// top-level directory is listed under its scenario id, with its poster.
type FilesRoot = "logs" | "e2e" | "media";
const ROOTS: FilesRoot[] = ["logs", "e2e", "media"];
const VIDEO_EXTENSIONS = [".webm", ".mp4"];

interface FileNode {
  name: string;
  path: string;
  type: "dir" | "file";
  size: number;
  children?: FileNode[];
}

interface Selected {
  root: FilesRoot;
  path: string;
  name: string;
}

function isVideo(name: string): boolean {
  return VIDEO_EXTENSIONS.some((ext) => name.toLowerCase().endsWith(ext));
}

export function FilesPanel() {
  const [trees, setTrees] = useState<Record<FilesRoot, FileNode[]> | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadToken, setReloadToken] = useState(0);
  const [selected, setSelected] = useState<Selected | null>(null);
  const [content, setContent] = useState<string | null>(null);
  const [contentError, setContentError] = useState<string | null>(null);
  const [chapters, setChapters] = useState<Array<{ title: string; start: number }>>([]);
  const videoRef = useRef<HTMLVideoElement>(null);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());

  useEffect(() => {
    let cancelled = false;
    const base = getMcpBaseUrl();
    if (!base) {
      setTrees({ logs: [], e2e: [], media: [] });
      setLoadError(uiText("filesUnavailable"));
      return;
    }
    setLoadError(null);
    Promise.all(
      ROOTS.map((root) =>
        fetch(`${base}/files/tree?root=${root}`)
          .then((res) => (res.ok ? res.json() : { entries: [] }))
          .then((data: { entries?: FileNode[] }) => [root, data.entries ?? []] as const),
      ),
    )
      .then((pairs) => {
        if (cancelled) return;
        setTrees(Object.fromEntries(pairs) as Record<FilesRoot, FileNode[]>);
      })
      .catch((e: unknown) => {
        if (cancelled) return;
        setLoadError(e instanceof Error ? e.message : "Failed to load files");
        setTrees({ logs: [], e2e: [], media: [] });
      });
    return () => {
      cancelled = true;
    };
  }, [reloadToken]);

  useEffect(() => {
    setContent(null);
    setContentError(null);
    if (!selected || isVideo(selected.name)) return;
    const base = getMcpBaseUrl();
    if (!base) return;
    let cancelled = false;
    fetch(`${base}/files/content?root=${selected.root}&path=${encodeURIComponent(selected.path)}`)
      .then((res) => (res.ok ? res.text() : Promise.reject(new Error(`HTTP ${res.status}`))))
      .then((text) => {
        if (!cancelled) setContent(text);
      })
      .catch((e: unknown) => {
        if (!cancelled) setContentError(e instanceof Error ? e.message : "Failed to load file");
      });
    return () => {
      cancelled = true;
    };
  }, [selected]);

  // Scenario demos (media/<scenario>/<run>/) carry a chapters.json next to the video.
  useEffect(() => {
    setChapters([]);
    const base = getMcpBaseUrl();
    if (!selected || selected.root !== "media" || !isVideo(selected.name) || !base) return;
    let cancelled = false;
    const path = selected.path.replace(/[^/]*$/, "chapters.json");
    fetch(`${base}/files/content?root=media&path=${encodeURIComponent(path)}`)
      .then((res) => (res.ok ? res.json() : []))
      .then((list: Array<{ title: string; start: number }>) => {
        if (!cancelled && Array.isArray(list)) setChapters(list);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [selected]);

  const refresh = useCallback(() => setReloadToken((n) => n + 1), []);
  // CON-020: re-runs the content fetch for the file already selected — a new
  // `selected` identity is what the effect above watches, so the same file is
  // requested again without touching the page.
  const retryContent = useCallback(() => setSelected((s) => (s ? { ...s } : s)), []);

  const toggleCollapsed = useCallback((key: string) => {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(key)) {
        next.delete(key);
      } else {
        next.add(key);
      }
      return next;
    });
  }, []);

  const base = getMcpBaseUrl();
  const streamUrl =
    selected && isVideo(selected.name) && base
      ? `${base}/files/stream?root=${selected.root}&path=${encodeURIComponent(selected.path)}`
      : null;

  function renderNode(root: FilesRoot, node: FileNode, depth: number) {
    if (node.type === "dir") {
      const key = `${root}:${node.path}`;
      const isCollapsed = collapsed.has(key);
      return (
        <div key={node.path} className="files-panel-node files-panel-dir">
          <button
            type="button"
            className="files-panel-node-label files-panel-dir-toggle"
            style={{ paddingLeft: depth * 16 }}
            onClick={() => toggleCollapsed(key)}
            aria-expanded={!isCollapsed}
            data-testid={`files-panel-dir-${root}-${node.path}`}
          >
            {isCollapsed ? "▶" : "▼"} {node.name}/
          </button>
          {!isCollapsed && (node.children ?? []).map((child) => renderNode(root, child, depth + 1))}
        </div>
      );
    }
    const isActive = selected?.root === root && selected?.path === node.path;
    return (
      <button
        key={node.path}
        type="button"
        className={`files-panel-node files-panel-file ${isActive ? "active" : ""}`}
        style={{ paddingLeft: depth * 16 }}
        onClick={() => setSelected({ root, path: node.path, name: node.name })}
        data-testid={`files-panel-file-${root}-${node.path}`}
      >
        {node.name}
      </button>
    );
  }

  const posterUrl =
    streamUrl && selected && selected.root === "media" && base
      ? `${base}/files/stream?root=media&path=${encodeURIComponent(
          selected.path.replace(/[^/]*$/, "poster.png"),
        )}`
      : null;

  return (
    <div className="files-panel" data-spec-id="WID-066" data-testid="workspace-panel-files">
      <div className="files-panel-tree" data-testid="files-panel-tree">
        <div className="files-panel-toolbar">
          <button type="button" className="files-panel-refresh report-button" onClick={refresh} data-testid="files-panel-refresh">
            {uiText("filesRefresh")}
          </button>
        </div>
        {trees === null ? (
          <LoadingState
            message={uiText("filesTreeLoading")}
            source={uiText("filesTreeSource")}
            onRetry={refresh}
          />
        ) : (
          ROOTS.map((root) => (
            <div key={root} className="files-panel-root">
              <div className="files-panel-root-label">{root}/</div>
              {(trees[root] ?? []).length === 0 ? (
                <EmptyState message={uiText("filesEmpty")} />
              ) : (
                trees[root].map((node) => renderNode(root, node, 1))
              )}
            </div>
          ))
        )}
        {loadError && <p className="files-panel-hint">{loadError}</p>}
      </div>
      <div className="files-panel-viewer" data-testid="files-panel-viewer">
        {!selected && <p className="files-panel-message">{uiText("filesSelect")}</p>}
        {selected && streamUrl && (
          <video ref={videoRef} className="files-panel-video" src={streamUrl} poster={posterUrl ?? undefined} controls data-testid="files-panel-video" />
        )}
        {selected && streamUrl && chapters.length > 0 && (
          <ol className="demo-record-chapters" data-testid="files-panel-chapters">
            {chapters.map((c, i) => (
              <li key={i}>
                <button
                  type="button"
                  onClick={() => {
                    if (videoRef.current) videoRef.current.currentTime = c.start;
                  }}
                >
                  <span className="demo-record-time">
                    {Math.floor(c.start / 60)}:{String(Math.floor(c.start % 60)).padStart(2, "0")}
                  </span>{" "}
                  {c.title}
                </button>
              </li>
            ))}
          </ol>
        )}
        {selected && !streamUrl && (
          <div className="files-panel-text" data-testid="files-panel-text">
            {contentError ? (
              <p className="files-panel-hint">{contentError}</p>
            ) : content === null ? (
              <LoadingState
                message={uiText("filesContentLoading")}
                source={uiText("filesContentSource")}
                onRetry={retryContent}
              />
            ) : (
              <pre>{content}</pre>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
