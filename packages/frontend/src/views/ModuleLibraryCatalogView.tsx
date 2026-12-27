"use client";

/**
 * ModuleLibraryCatalogView — Design × Text module library catalog with semantic
 * search and open-project fit metadata.
 *
 * @implements WID-168
 * @implements WID-168.render_module_library_catalog
 */
import { useEffect, useRef, useState, type FormEvent } from "react";
import { useMcp } from "@/mcp/McpContext";
import { EmptyState, ErrorBanner, LoadingState } from "@/components/ui";
import { uiText } from "@/config/uiPresentation";
import { isUnauthorizedView } from "@/shell/unauthorizedView";
import type { ViewComponentProps } from "@/shell/types";

export interface ModuleProjectFit {
  score: number;
  percent: number;
  level: string;
  label: string;
  compatible: boolean;
  included: boolean;
  methodology_match: boolean;
  modification_match: boolean;
  schema_valid: boolean;
  reasons: string[];
}

export interface ModuleCatalogEntry {
  id: string;
  name: string;
  version: string;
  description: string;
  methodology: string;
  methodology_modification: number;
  author: string;
  price_usd: number;
  rating: number;
  tags: string[];
  element_count: number;
  aspects: string[];
  languages: string[];
  semantic_score: number;
  lexical_score: number;
  search_score: number;
  relevance_score: number;
  fit_score: number;
  fit: ModuleProjectFit;
}

export interface ModuleLibrarySearchResponse {
  status: string;
  query: string;
  semantic_status: string;
  semantic_message?: string;
  project?: {
    methodology: string | null;
    methodology_modification: number | null;
    active_aspects: string[];
    languages: string[];
  };
  total_catalog: number;
  count: number;
  modules: ModuleCatalogEntry[];
}

const SEARCH_DEBOUNCE_MS = 150;

function formatPriceUsd(priceUsd: number): string {
  const numeric = Number.isFinite(priceUsd) ? priceUsd : 0;
  return numeric > 0 ? `$${numeric.toFixed(2)}` : "Free";
}

function formatRating(rating: number): string {
  const numeric = Number.isFinite(rating) ? rating : 0;
  return `★ ${numeric.toFixed(1)} / 5`;
}

function formatMethodologyLabel(methodology: string, modification: number): string {
  return `${methodology} · mod ${modification}`;
}

// @implements WID-168
// @implements WID-168.render_module_library_catalog
export function ModuleLibraryCatalogView(_props: Partial<ViewComponentProps> = {}) {
  const mcp = useMcp();
  const [inputQuery, setInputQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [compatibleOnly, setCompatibleOnly] = useState(false);
  const [nonce, setNonce] = useState(0);
  const [data, setData] = useState<ModuleLibrarySearchResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [settledKey, setSettledKey] = useState<string | null>(null);
  const [busyModuleId, setBusyModuleId] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<{
    moduleId: string;
    kind: "ok" | "error";
    text: string;
  } | null>(null);
  const requestSeqRef = useRef(0);
  const readOnlyView = isUnauthorizedView();

  useEffect(() => {
    const trimmed = inputQuery.trim();
    if (trimmed === debouncedQuery) return;
    if (trimmed === "") {
      setDebouncedQuery("");
      return;
    }
    const timer = setTimeout(() => {
      setDebouncedQuery(trimmed);
    }, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [inputQuery, debouncedQuery]);

  const activeRequestKey = `${debouncedQuery}::${compatibleOnly ? "1" : "0"}::${nonce}`;

  useEffect(() => {
    let cancelled = false;
    const seq = ++requestSeqRef.current;
    setError(null);

    mcp
      .callToolJson<ModuleLibrarySearchResponse>("search_module_library", {
        query: debouncedQuery,
        compatible_only: compatibleOnly,
        poll: false,
      })
      .then((response) => {
        if (cancelled || seq !== requestSeqRef.current) return;
        setData(response);
        setSettledKey(activeRequestKey);
      })
      .catch((err: unknown) => {
        if (cancelled || seq !== requestSeqRef.current) return;
        setError(err instanceof Error ? err.message : "Failed to load module library catalog");
        setSettledKey(activeRequestKey);
      });

    return () => {
      cancelled = true;
    };
  }, [mcp, debouncedQuery, compatibleOnly, nonce, activeRequestKey]);

  const trimmedInput = inputQuery.trim();
  const pendingDebounce = trimmedInput !== debouncedQuery;
  const loading = pendingDebounce || (!error && settledKey !== activeRequestKey);

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (trimmedInput !== debouncedQuery) {
      setDebouncedQuery(trimmedInput);
    }
  };

  const handleClear = () => {
    setInputQuery("");
    setDebouncedQuery("");
  };

  const handleRetry = () => {
    setError(null);
    setNonce((n) => n + 1);
  };

  const handleIncludeModule = async (entry: ModuleCatalogEntry) => {
    if (readOnlyView || busyModuleId) return;
    setBusyModuleId(entry.id);
    setActionNotice(null);
    try {
      const res = await mcp.callToolJson<{
        ok?: boolean;
        error?: string;
        source_id?: string;
        relay?: { provisioned?: boolean; endpoint?: string };
      }>("include_module", {
        module_id: entry.id,
        version: entry.version,
      });
      if (res && res.ok === false) {
        setActionNotice({
          moduleId: entry.id,
          kind: "error",
          text: res.error || `Failed to add ${entry.name}`,
        });
      } else {
        const parts = [`Added ${entry.name}`];
        if (res?.source_id) parts.push(`(${res.source_id})`);
        if (res?.relay?.provisioned) parts.push("· Cloud inbox provisioned");
        setActionNotice({
          moduleId: entry.id,
          kind: "ok",
          text: parts.join(" "),
        });
        setNonce((n) => n + 1);
      }
    } catch (err: unknown) {
      setActionNotice({
        moduleId: entry.id,
        kind: "error",
        text: err instanceof Error ? err.message : `Failed to add ${entry.name}`,
      });
    } finally {
      setBusyModuleId(null);
    }
  };

  const handleRemoveModule = async (entry: ModuleCatalogEntry) => {
    if (readOnlyView || busyModuleId) return;
    setBusyModuleId(entry.id);
    setActionNotice(null);
    try {
      const res = await mcp.callToolJson<{
        ok?: boolean;
        error?: string;
        source_id?: string;
      }>("remove_module", {
        module_id: entry.id,
        reason: "Removed from Module Library UI",
      });
      if (res && res.ok === false) {
        setActionNotice({
          moduleId: entry.id,
          kind: "error",
          text: res.error || `Failed to remove ${entry.name}`,
        });
      } else {
        setActionNotice({
          moduleId: entry.id,
          kind: "ok",
          text: `Removed ${entry.name}${res?.source_id ? ` (${res.source_id})` : ""}`,
        });
        setNonce((n) => n + 1);
      }
    } catch (err: unknown) {
      setActionNotice({
        moduleId: entry.id,
        kind: "error",
        text: err instanceof Error ? err.message : `Failed to remove ${entry.name}`,
      });
    } finally {
      setBusyModuleId(null);
    }
  };

  const modules = data?.modules ?? [];
  const totalCatalog = data?.total_catalog ?? modules.length;
  const projectMethodology = data?.project?.methodology;
  const projectModification = data?.project?.methodology_modification;
  const activeQuery = data?.query ?? debouncedQuery;

  return (
    <div
      className="module-library-catalog"
      data-testid="view-module-library-catalog"
      data-spec-id="WID-168"
      data-loading={loading ? "true" : "false"}
      data-loaded-query={data ? activeQuery : ""}
      aria-busy={loading}
    >
      <div className="module-catalog-toolbar">
        <form className="module-catalog-search-form" role="search" onSubmit={handleSubmit}>
          <input
            type="search"
            className="module-catalog-search-input"
            data-testid="module-catalog-search-input"
            aria-label="Search requirements modules by meaning"
            placeholder="Search modules by meaning (e.g., feedback defect reports, billing invoices, OAuth2 SSO)…"
            value={inputQuery}
            onChange={(event) => setInputQuery(event.target.value)}
          />
          {inputQuery.length > 0 && (
            <button
              type="button"
              className="toolbar-btn module-catalog-clear-btn"
              data-testid="module-catalog-search-clear"
              aria-label="Clear search query"
              onClick={handleClear}
            >
              Clear
            </button>
          )}
          <label className="module-catalog-compatible-toggle">
            <input
              type="checkbox"
              data-testid="module-catalog-compatible-only"
              checked={compatibleOnly}
              onChange={(event) => setCompatibleOnly(event.target.checked)}
            />
            <span>Compatible only</span>
          </label>
        </form>

        {data && (
          <div className="module-catalog-summary" data-testid="module-catalog-summary">
            <span className="module-catalog-count" data-testid="module-catalog-count">
              {`${modules.length} of ${totalCatalog} modules`}
            </span>
            {projectMethodology && (
              <span className="module-catalog-project-chip" data-testid="module-catalog-project-context">
                {`Open project: ${formatMethodologyLabel(projectMethodology, projectModification ?? 1)}`}
              </span>
            )}
            {activeQuery && (
              <span className="module-catalog-mode-chip" data-testid="module-catalog-search-mode">
                {data.semantic_status === "ok" ? "Semantic match" : "Keyword match"}
              </span>
            )}
          </div>
        )}
      </div>

      {error ? (
        <ErrorBanner message={error} hint={uiText("traceMapMcpHint")} onRetry={handleRetry} />
      ) : !data ? (
        <LoadingState
          message={uiText("catalogLoading")}
          source={uiText("catalogSource")}
          onRetry={handleRetry}
        />
      ) : modules.length === 0 ? (
        <EmptyState message={uiText("catalogEmpty")} />
      ) : (
        <div className="module-catalog-grid" data-testid="module-catalog-list">
          {modules.map((entry) => {
            const fitLevel = entry.fit?.level || "unknown";
            const fitLabel = entry.fit?.label || "Unknown fit";
            const primaryReason = entry.fit?.reasons?.[0] || "";
            return (
              <article
                key={`${entry.id}@${entry.version}`}
                className="module-catalog-card"
                data-testid="module-catalog-card"
                data-module-id={entry.id}
              >
                <header className="module-catalog-card-header">
                  <div className="module-catalog-card-heading">
                    <h3 className="module-catalog-card-title" data-testid="module-card-title">
                      {entry.name}
                    </h3>
                    <span className="module-catalog-version" data-testid="module-card-version">
                      {`v${entry.version}`}
                    </span>
                  </div>
                  <div className="module-catalog-fit-group">
                    {entry.fit?.included && (
                      <span className="module-catalog-included-badge" data-testid="module-card-included">
                        Included
                      </span>
                    )}
                    <span
                      className={`module-catalog-fit-badge module-catalog-fit-badge--${fitLevel}`}
                      data-testid="module-card-fit"
                      data-fit-level={fitLevel}
                    >
                      {fitLabel}
                    </span>
                  </div>
                </header>

                <p className="module-catalog-card-description" data-testid="module-card-description">
                  {entry.description}
                </p>

                <dl className="module-catalog-meta">
                  <div className="module-catalog-meta-item">
                    <dt>Methodology</dt>
                    <dd data-testid="module-card-methodology">
                      {formatMethodologyLabel(entry.methodology, entry.methodology_modification)}
                    </dd>
                  </div>
                  <div className="module-catalog-meta-item">
                    <dt>Author</dt>
                    <dd data-testid="module-card-author">{entry.author || "—"}</dd>
                  </div>
                  <div className="module-catalog-meta-item">
                    <dt>Price</dt>
                    <dd data-testid="module-card-price">{formatPriceUsd(entry.price_usd)}</dd>
                  </div>
                  <div className="module-catalog-meta-item">
                    <dt>Rating</dt>
                    <dd data-testid="module-card-rating">{formatRating(entry.rating)}</dd>
                  </div>
                  <div className="module-catalog-meta-item module-catalog-meta-item--wide">
                    <dt>Project fit</dt>
                    <dd data-testid="module-card-fit-detail">
                      {primaryReason ? `${fitLabel} — ${primaryReason}` : fitLabel}
                    </dd>
                  </div>
                </dl>

                <footer className="module-catalog-card-footer">
                  <span className="module-catalog-element-count" data-testid="module-card-elements">
                    {`${entry.element_count} ${entry.element_count === 1 ? "element" : "elements"}`}
                  </span>
                  {activeQuery && (
                    <span className="module-catalog-relevance" data-testid="module-card-relevance">
                      {`Match ${Math.round(entry.relevance_score * 100)}%`}
                    </span>
                  )}
                  {entry.tags.length > 0 && (
                    <div className="module-catalog-tags" data-testid="module-card-tags">
                      {entry.tags.map((tag) => (
                        <span key={tag} className="module-catalog-tag">
                          {tag}
                        </span>
                      ))}
                    </div>
                  )}
                  {!readOnlyView && (
                    <div className="module-catalog-card-actions">
                      {entry.fit?.included ? (
                        <button
                          type="button"
                          className="module-catalog-btn module-catalog-btn--danger"
                          data-testid="module-card-remove"
                          disabled={busyModuleId !== null}
                          onClick={() => void handleRemoveModule(entry)}
                        >
                          {busyModuleId === entry.id ? "Removing…" : "Remove"}
                        </button>
                      ) : (
                        <button
                          type="button"
                          className="module-catalog-btn module-catalog-btn--primary"
                          data-testid="module-card-add"
                          disabled={busyModuleId !== null}
                          onClick={() => void handleIncludeModule(entry)}
                        >
                          {busyModuleId === entry.id ? "Adding…" : "Add to project"}
                        </button>
                      )}
                    </div>
                  )}
                </footer>
                {actionNotice && actionNotice.moduleId === entry.id && (
                  <p
                    className={`module-catalog-notice module-catalog-notice--${actionNotice.kind}`}
                    data-testid="module-card-notice"
                    role="status"
                  >
                    {actionNotice.text}
                  </p>
                )}
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}

// @implements WID-168
// @implements WID-168.render_module_library_catalog
export function render_module_library_catalog(props: Partial<ViewComponentProps> = {}) {
  return <ModuleLibraryCatalogView {...props} />;
}
