"use client";

/**
 * @implements WID-065
 * @implements REQ-190
 *
 * StandPanel — the Workspace "stand" tab (SRC-BUG-064): a full-panel iframe
 * pointed at the `base_url` attribute of a selected `host` element
 * (HOST-*). With more than one host element in the spec, a picker is
 * shown and the choice is persisted to `?view=workspace&tab=stand&host=<id>`
 * (`standUrl.ts`); with zero or one, the picker is omitted. Missing/empty
 * `base_url`, or no host elements at all, renders an explicit
 * placeholder naming the missing attribute plus a retry button instead of a
 * blank iframe.
 *
 * The iframe is `width:100%;height:100%` inside a flex-column panel that is
 * itself 100% of `.workspace-panel` (`globals.css`), so it re-flows on its
 * own for a tablet orientation change — no `resize`/`orientationchange`
 * listener is needed to recompute a size the CSS box model already tracks.
 * Keying the iframe on the environment id forces a fresh `<iframe>` (and a
 * fresh navigation) on every environment switch, rather than reusing the
 * previous one's now-stale document while `src` updates underneath it.
 *
 * @implements CON-020 — the panel's wait for the environment list is a
 * finite state: the shared `LoadingState` gives up after the configured
 * limit and names the source it waited on, and its retry button re-runs the
 * read through `retryLoad` without a page reload.
 *
 * @implements REQ-054 — the stand is never the spec-editor itself. The HOST-*
 * address is compared with the address of the running app before it is
 * embedded (`standSelfReference.ts`), and the document that does load is
 * inspected on `load`, through its own nested frames as well, so the
 * recursion is refused at any nesting depth. Either way the panel shows the
 * placeholder naming the checked address and the HOST-* attribute to fix
 * instead of an iframe.
 */
import { useEffect, useState } from "react";
import { LoadingState } from "@/components/ui";
import { uiText } from "@/config/uiPresentation";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementTree, invalidateElementList } from "@/mcp/elementList";
import { fetchElementAttributes, invalidateElementAttributes } from "@/mcp/elementAttributes";
import { readWithDeadline } from "@/mcp/readDeadline";
import type { ElementSummary } from "@/graph/types";
import {
  specEditorDocumentDepth,
  standDocumentSelfReference,
  standUrlSelfReference,
  type StandUrlCheck,
} from "./standSelfReference";
import { useStandEnvUrlState } from "./standUrl";

interface EnvironmentOption {
  id: string;
  title: string;
  baseUrl: string | null;
}

/** Leave rendering time inside REQ-190's 3.5 s limit. */
export const ENVIRONMENT_TIMEOUT_MS = 3200;

function toEnvironmentOption(el: ElementSummary, attributes: Record<string, unknown>): EnvironmentOption {
  const raw = attributes.base_url;
  const baseUrl = typeof raw === "string" && raw.trim() !== "" ? raw.trim() : null;
  return { id: el.id, title: el.title || el.id, baseUrl };
}

export function StandPanel() {
  const mcp = useMcp();
  const [environments, setEnvironments] = useState<EnvironmentOption[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadToken, setReloadToken] = useState(0);
  // Tracks the env id + attempt whose iframe failed to load (a network-level
  // failure, not a same-origin page rendering its own error) — AC-1 requires
  // the same placeholder-with-retry for "environment unreachable" as for a
  // missing `base_url`, not a permanently blank iframe.
  const [failed, setFailed] = useState<{ envId: string; attempt: number } | null>(null);
  // REQ-054: an address that looked external but served the spec-editor anyway
  // (directly, or inside one of the loaded document's own frames).
  const [selfDocument, setSelfDocument] = useState<{ envId: string; check: StandUrlCheck } | null>(
    null,
  );

  useEffect(() => {
    let cancelled = false;
    setLoadError(null);
    setEnvironments(null);
    // Explicit retries must not rejoin an earlier, hung transport request.
    // The element caches still share this page's reads with other panels.
    const client = { callToolJson: <T,>(name: string, args: Record<string, unknown>) =>
      mcp.callToolJson<T>(name, args, { timeoutMs: ENVIRONMENT_TIMEOUT_MS }) };
    // REQ-038: shared with the rest of this page load's readers.
    const read = fetchElementTree<{ elements: ElementSummary[] }>(client)
      .then(async (result) => {
        if (cancelled) return [];
        const hosts = (result.elements ?? [])
          // @implements REQ-086 — stands are `host` (HOST-*) elements.
          .filter((el) => el.element_type === "host");
        const attributes = await fetchElementAttributes(client, hosts.map((el) => el.id));
        return hosts.map((el) => toEnvironmentOption(el, attributes[el.id] ?? {}));
      });
    readWithDeadline(read, "Environment list and host attributes", ENVIRONMENT_TIMEOUT_MS)
      .then((envs) => { if (!cancelled) setEnvironments(envs); })
      .catch((e: unknown) => {
        if (cancelled) return;
        setLoadError(e instanceof Error ? e.message : "Failed to load environments");
        setEnvironments([]);
        cancelled = true;
      });
    return () => {
      cancelled = true;
    };
  }, [mcp, reloadToken]);

  const availableIds = environments?.map((e) => e.id) ?? [];
  const defaultId = environments?.find((e) => e.baseUrl && standUrlSelfReference(e.baseUrl, typeof window === "undefined" ? null : window.location.href).embeddable)?.id ?? null;
  const [selectedEnvId, setSelectedEnvId] = useStandEnvUrlState(availableIds, undefined, defaultId);
  const selected = environments?.find((e) => e.id === selectedEnvId) ?? null;
  const [iframeAttempt, setIframeAttempt] = useState(0);

  const retryLoad = () => {
    invalidateElementList();
    invalidateElementAttributes();
    setSelfDocument(null);
    setReloadToken((n) => n + 1);
  };
  const retryIframe = () => {
    setFailed(null);
    setSelfDocument(null);
    setIframeAttempt((n) => n + 1);
  };
  const iframeFailed = !!selected && failed?.envId === selected.id && failed.attempt === iframeAttempt;

  // REQ-054: the address check runs on every render (it is pure and cheap), the
  // document check only after a load; a verdict about another environment is
  // dropped as soon as the selection moves on.
  const appUrl = typeof window === "undefined" ? null : window.location.href;
  const urlCheck = selected?.baseUrl ? standUrlSelfReference(selected.baseUrl, appUrl) : null;
  const documentCheck = selected && selfDocument?.envId === selected.id ? selfDocument.check : null;
  const selfReference = documentCheck ?? (urlCheck && !urlCheck.embeddable ? urlCheck : null);

  const inspectLoadedDocument = (frame: HTMLIFrameElement | null) => {
    if (!frame || !selected) return;
    let depth: number | null;
    try {
      depth = specEditorDocumentDepth(frame.contentDocument);
    } catch {
      // Cross-origin document: nothing of this origin's app can be inside it.
      return;
    }
    if (depth === null) return;
    setSelfDocument({
      envId: selected.id,
      check: standDocumentSelfReference(depth, urlCheck?.checkedUrl ?? selected.baseUrl),
    });
  };

  if (environments === null) {
    return (
      <div className="stand-panel" data-spec-id="WID-065" data-testid="workspace-panel-stand">
        <LoadingState
          message={uiText("standLoading")}
          source={uiText("standSource")}
          onRetry={retryLoad}
        />
      </div>
    );
  }

  if (environments.length === 0) {
    return (
      <div className="stand-panel" data-spec-id="WID-065" data-testid="workspace-panel-stand">
        <div className="stand-panel-empty" data-testid="stand-panel-missing-env">
          <p className="stand-panel-message">
            {loadError ? uiText("standReadError", { reason: loadError }) : uiText("standNoEnv")}
          </p>
          <button type="button" className="stand-panel-retry" onClick={retryLoad} data-testid="stand-panel-retry">
            {uiText("retry")}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="stand-panel" data-spec-id="WID-065" data-testid="workspace-panel-stand">
      {environments.length > 1 && (
        <div className="stand-panel-selector" data-testid="stand-panel-env-select">
          <label htmlFor="stand-panel-env-picker">{uiText("standEnvironment")}</label>
          <select
            id="stand-panel-env-picker"
            value={selectedEnvId ?? ""}
            onChange={(e) => setSelectedEnvId(e.target.value)}
          >
            {!selected && <option value="">{uiText("standChooseEnvironment")}</option>}
            {environments.map((env) => (
              <option key={env.id} value={env.id}>
                {env.title}
              </option>
            ))}
          </select>
        </div>
      )}
      {selfReference ? (
        <div className="stand-panel-empty" data-testid="stand-panel-self-reference">
          <p className="stand-panel-message">{selfReference.reason}</p>
          <p className="stand-panel-hint">
            {uiText("standCheckedUrl")}: <code>{selfReference.checkedUrl ?? selected?.baseUrl}</code>.{" "}
            {uiText("standFixAttribute", { attribute: selfReference.attribute })}{" "}
            <strong>{selected?.id ?? selectedEnvId}</strong>.
          </p>
          <button
            type="button"
            className="stand-panel-retry"
            onClick={retryLoad}
            data-testid="stand-panel-retry"
          >
            {uiText("retry")}
          </button>
        </div>
      ) : selected?.baseUrl && !iframeFailed ? (
        <iframe
          key={`${selected.id}-${iframeAttempt}`}
          className="stand-panel-iframe"
          src={selected.baseUrl}
          title={uiText("standTitle", { title: selected.title })}
          data-testid="stand-panel-iframe"
          onLoad={(event) => inspectLoadedDocument(event.currentTarget)}
          onErrorCapture={() => setFailed({ envId: selected.id, attempt: iframeAttempt })}
        />
      ) : (
        <div className="stand-panel-empty" data-testid="stand-panel-missing-url">
          <p className="stand-panel-message">
            {selected?.baseUrl ? (
              <>
                {uiText("standUnreachable", { id: selected.id })}
              </>
            ) : (
              <>
                {selected ? uiText("standNoBaseUrl", { id: selected.id }) : uiText("standNoUsableUrl", { ids: availableIds.join(", ") })}
              </>
            )}
          </p>
          {selected && !selected.baseUrl && <p className="stand-panel-hint">{uiText("standSetBaseUrl", { id: selected.id })}</p>}
          <button
            type="button"
            className="stand-panel-retry"
            onClick={iframeFailed ? retryIframe : retryLoad}
            data-testid="stand-panel-retry"
          >
            {uiText("retry")}
          </button>
        </div>
      )}
    </div>
  );
}
