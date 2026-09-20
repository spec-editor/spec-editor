"use client";

/**
 * EditToolbar — task 9.6's toolbar for creating an element, running
 * validation, and exporting the SRS, from the web UI. Exported for the
 * coordinator to mount in `pages/index.tsx` (this task does not touch that
 * file) — typically in the top `.toolbar` row, alongside the aspect chips.
 *
 * ── Props contract ──────────────────────────────────────────────────────
 *   - `defaultAspect?: string` — preselects the aspect in the "＋ New
 *     element" modal's `ElementForm` (e.g. the page's current
 *     `diagramAspect`). Omit to let the methodology's first aspect win.
 *   - `onCreated(id: string): void` — called once, after `write_element`
 *     succeeds and the modal has closed. The host page should use this to
 *     refresh whatever else shows elements (tree, diagram) and typically
 *     navigate to the new element (`setSelectedElementId(id)` +
 *     `setShowDetail(true)` in `pages/index.tsx`'s current shape). Not
 *     called on a validation/server error — the modal stays open with the
 *     error shown inline instead.
 *   - `onValidate(): void` — called once `run_validate` returns
 *     successfully (pass *or* fail — this is "a run happened", not "it
 *     passed"). The host page should use this to switch its bottom panel
 *     to the Validation tab (`setBottomTab("validation")` in
 *     `pages/index.tsx`'s current shape) so the just-run result is visible.
 *     Not called on a transport/server error — the toolbar shows that
 *     inline itself (see `edit-toolbar-error` below the button) and does
 *     not ask the host to switch tabs to show nothing new.
 *   - `onExport(): void` — called once `export_srs` returns successfully,
 *     after this toolbar has already triggered the browser download (or
 *     shown the returned path — see below). A hook for the host page (e.g.
 *     a toast); nothing here depends on it being wired up.
 *
 * ── Visibility ──────────────────────────────────────────────────────────
 * "＋ New element" is disabled (not hidden — Validate/Export stay usable
 * either way) when `write_element` isn't in `listTools()` — checked once
 * on mount via the shared `mcp` client, same rule `ElementDetail` applies
 * to its own Edit/Delete controls.
 *
 * ── export_srs's actual return shape (read before changing this) ────────
 * Confirmed by reading `src/mcp/exporter.py`/`src/agents/tools_code.py`:
 * `export_srs` always writes the *full* SRS to `<project_path>/srs.md` on
 * the server's filesystem, but its JSON-RPC response's `content` field is
 * only a **preview** (first 20 elements per section, each truncated to 500
 * chars) — there is no `path` field in the live response. This toolbar
 * still downloads that `content` as `srs.md` (better than nothing, and
 * matches the task's stated contract: "if it returns content, trigger a
 * download") and says so explicitly next to the button, rather than
 * silently handing the user a truncated file under the same name as the
 * real one. If a future server version adds a `path` field instead (or as
 * well), it's shown rather than downloaded, per that same contract.
 */
import { useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { ElementForm } from "@/components/edit/ElementForm";

export interface EditToolbarProps {
  defaultAspect?: string;
  onCreated: (id: string) => void;
  onValidate: () => void;
  onExport: () => void;
  className?: string;
}

interface RunValidateResult {
  passed: boolean;
  errors?: unknown[];
  warnings?: unknown[];
}

interface ExportSrsResult {
  status?: string;
  sections?: number;
  elements?: number;
  content?: string;
  path?: string;
}

/** Guarded Blob-URL download — works in a standalone browser and in the
 * VS Code webview (both have `Blob`/`URL.createObjectURL`); wrapped so a
 * sandbox that lacks them degrades to "no download" instead of throwing. */
function downloadTextFile(filename: string, content: string): boolean {
  try {
    const blob = new Blob([content], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    return true;
  } catch {
    return false;
  }
}

export function EditToolbar({ defaultAspect, onCreated, onValidate, onExport, className }: EditToolbarProps) {
  const mcp = useMcp();
  const [canWrite, setCanWrite] = useState<boolean | null>(null);
  const [showCreate, setShowCreate] = useState(false);

  const [validating, setValidating] = useState(false);
  const [validateInfo, setValidateInfo] = useState<string | null>(null);
  const [validateError, setValidateError] = useState<string | null>(null);
  const [validatePassed, setValidatePassed] = useState<boolean | null>(null);

  const [exporting, setExporting] = useState(false);
  const [exportInfo, setExportInfo] = useState<string | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    mcp
      .listTools()
      .then((tools) => {
        if (!cancelled) setCanWrite(tools.some((t) => t.name === "write_element"));
      })
      .catch(() => {
        if (!cancelled) setCanWrite(false);
      });
    return () => {
      cancelled = true;
    };
  }, [mcp]);

  function handleValidate() {
    setValidating(true);
    setValidateError(null);
    mcp
      .callToolJson<RunValidateResult>("run_validate", {})
      .then((r) => {
        const count = (r.errors?.length ?? 0) + (r.warnings?.length ?? 0);
        setValidatePassed(r.passed);
        setValidateInfo(
          r.passed ? "All checks passed" : `${count} issue${count !== 1 ? "s" : ""} found`,
        );
        onValidate();
      })
      .catch((e: unknown) => setValidateError(e instanceof Error ? e.message : "run_validate failed"))
      .finally(() => setValidating(false));
  }

  function handleExport() {
    setExporting(true);
    setExportError(null);
    mcp
      .callToolJson<ExportSrsResult>("export_srs", {})
      .then((r) => {
        if (typeof r.content === "string" && r.content.length > 0) {
          const downloaded = downloadTextFile("srs.md", r.content);
          setExportInfo(
            `Exported ${r.sections ?? "?"} section(s), ${r.elements ?? "?"} element(s)` +
              (downloaded
                ? " — downloaded a preview; the full document was also written to the project's srs.md"
                : " — download unavailable in this environment; the full document was written to the project's srs.md"),
          );
        } else if (typeof r.path === "string") {
          setExportInfo(`Exported to ${r.path}`);
        } else {
          setExportInfo("Export completed.");
        }
        onExport();
      })
      .catch((e: unknown) => setExportError(e instanceof Error ? e.message : "export_srs failed"))
      .finally(() => setExporting(false));
  }

  return (
    <div className={`edit-toolbar ${className || ""}`}>
      <button
        type="button"
        className="edit-toolbar-btn"
        disabled={canWrite === false}
        data-tip={
          canWrite === false
            ? "Disabled — this MCP server is read-only."
            : "Open a form to create a new element in the current aspect."
        }
        onClick={() => setShowCreate(true)}
      >
        ＋ New element
      </button>

      <button
        type="button"
        className="edit-toolbar-btn"
        disabled={validating}
        onClick={handleValidate}
        data-tip="Run the spec's validation checks now and show the results in the Validation tab."
      >
        {validating ? "Validating…" : "Validate"}
      </button>
      {validateInfo && (
        <span className={`edit-toolbar-result ${validatePassed ? "edit-toolbar-result--ok" : "edit-toolbar-result--warn"}`}>
          {validateInfo}
        </span>
      )}
      {validateError && <span className="edit-toolbar-error">⚠️ {validateError}</span>}

      <button
        type="button"
        className="edit-toolbar-btn"
        disabled={exporting}
        onClick={handleExport}
        data-tip="Write the full SRS document to the project's srs.md and download a preview copy."
      >
        {exporting ? "Exporting…" : "Export"}
      </button>
      {exportInfo && <span className="edit-toolbar-result">{exportInfo}</span>}
      {exportError && <span className="edit-toolbar-error">⚠️ {exportError}</span>}

      {showCreate && (
        <div className="edit-modal-overlay" role="presentation" onClick={() => setShowCreate(false)}>
          <div className="edit-modal" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="New element">
            <div className="edit-modal-header">
              <span className="edit-modal-title">New element</span>
              <button
                type="button"
                className="edit-modal-close"
                aria-label="Close"
                data-tip="Discard this new element and dismiss the form."
                onClick={() => setShowCreate(false)}
              >
                ✕
              </button>
            </div>
            <div className="edit-modal-body">
              <ElementForm
                mode="create"
                defaultAspect={defaultAspect}
                onSaved={(id) => {
                  setShowCreate(false);
                  onCreated(id);
                }}
                onCancel={() => setShowCreate(false)}
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
