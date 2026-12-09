"use client";

/**
 * BreakpointInspector — the inspector mounted in the design × text card of a
 * breakpoint element: captured context, binding candidates (one row each,
 * Confirm/Reject, inline read-only target preview), the dialogue transcript
 * with its draft, Formulate and a status timeline. The lifecycle action
 * (Mark obsolete / Restore with confirmation and Undo) is the same
 * `BreakpointRowActions` the Delivery row uses, so card and row share one
 * implementation, one MCP call and one change event. Reads and writes go
 * through the existing breakpoint MCP tools.
 *
 * @implements WID-020
 * @implements CON-001 — the binding target is a toggle button
 * (aria-expanded/aria-controls); at most one preview is open, it is a named
 * read-only region, and the row's Confirm/Reject stay rendered beside it.
 * @implements CON-003 — lifecycle action in the header, away from the rows.
 */
import { useCallback, useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { BREAKPOINT_LIFECYCLE_EVENT, BreakpointRowActions } from "./BreakpointRowActions";

interface Candidate {
  target: string;
  element_type?: string | null;
  aspect?: string | null;
}
interface Draft {
  intent?: string;
  affected?: string[];
}
interface Turn {
  by: string;
  ts?: string;
  text: string;
  draft?: Draft | null;
}
interface Detail {
  id: string;
  title?: string;
  dialogue_status?: string;
  lifecycle?: string;
  attributes?: Record<string, unknown>;
  snapshot?: unknown;
  screenshot_url?: string | null;
}
type Preview = { title?: string; content?: string } | "missing" | null;

const EXCERPT = 400;

function CandidateRow({
  breakpointId,
  c,
  open,
  onToggle,
  onDecided,
}: {
  breakpointId: string;
  c: Candidate;
  open: boolean;
  onToggle: () => void;
  onDecided: () => void;
}) {
  const mcp = useMcp();
  const [preview, setPreview] = useState<Preview>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const regionId = `bp-preview-${c.target}`;
  const buttonId = `bp-target-${c.target}`;

  useEffect(() => {
    if (!open || preview) return;
    let live = true;
    mcp
      .callToolJson<{ title?: string; content?: string; error?: string }>("read_element", { element_id: c.target })
      .then((r) => live && setPreview(r.error ? "missing" : r))
      .catch(() => live && setPreview("missing"));
    return () => {
      live = false;
    };
  }, [open, preview, mcp, c.target]);

  const decide = (decision: "confirm" | "reject") => {
    setBusy(true);
    setError(null);
    mcp
      .callToolJson("breakpoint_confirm_binding", {
        id: breakpointId,
        element_ids: [c.target],
        decision,
        by: "human:web",
      })
      .then(onDecided)
      .catch((e: unknown) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setBusy(false));
  };

  const missing = preview === "missing";
  const title = preview && preview !== "missing" ? preview.title : undefined;
  const content = preview && preview !== "missing" ? (preview.content ?? "") : "";
  return (
    <li data-testid="bp-candidate-row">
      <button
        type="button"
        id={buttonId}
        className="toolbar-btn"
        aria-expanded={open}
        aria-controls={regionId}
        aria-label={`Preview ${c.target}${title ? ` — ${title}` : ""}`}
        data-testid="bp-candidate-target"
        onClick={onToggle}
      >
        {c.target} ({c.element_type ?? c.aspect ?? "?"})
      </button>{" "}
      <button
        type="button"
        className="toolbar-btn"
        disabled={busy || missing}
        data-testid="bp-candidate-confirm"
        onClick={() => decide("confirm")}
      >
        Confirm
      </button>{" "}
      <button
        type="button"
        className="toolbar-btn"
        disabled={busy}
        data-testid="bp-candidate-reject"
        onClick={() => decide("reject")}
      >
        Reject
      </button>
      {error && <span role="alert"> {error}</span>}
      {open && (
        <div
          id={regionId}
          role="region"
          aria-labelledby={buttonId}
          aria-live="polite"
          data-testid="bp-target-preview"
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              onToggle();
              document.getElementById(buttonId)?.focus();
            }
          }}
        >
          {preview === null && <p>Loading…</p>}
          {missing && <p>Target not found: {c.target}</p>}
          {preview && !missing && (
            <>
              <p>
                {c.target} · {c.element_type ?? c.aspect ?? "?"} · {title}
              </p>
              {content ? (
                <pre style={{ whiteSpace: "pre-wrap" }}>
                  {content.length > EXCERPT ? `${content.slice(0, EXCERPT)}… (truncated)` : content}
                </pre>
              ) : (
                <p>No content</p>
              )}
            </>
          )}
        </div>
      )}
    </li>
  );
}

export function BreakpointInspector({ breakpointId }: { breakpointId: string }) {
  const mcp = useMcp();
  const [detail, setDetail] = useState<Detail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [open, setOpen] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [lifecycle, setLifecycle] = useState<string | null>(null);
  const [key, setKey] = useState(0);
  const reload = useCallback(() => setKey((k) => k + 1), []);

  useEffect(() => {
    let live = true;
    mcp
      .callToolJson<Detail & { error?: string }>("breakpoint_get", { id: breakpointId })
      .then((r) => {
        if (!live) return;
        if (r.error) setError(r.error);
        else {
          setDetail(r);
          setLifecycle(r.lifecycle ?? null);
        }
      })
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : String(e)));
    mcp
      .callToolJson<{ candidates?: Candidate[] }>("breakpoint_bind_candidates", { id: breakpointId })
      .then((r) => live && setCandidates(r.candidates ?? []))
      .catch(() => {});
    mcp
      .callToolJson<{ turns?: Turn[] }>("breakpoint_transcript", { id: breakpointId })
      .then((r) => live && setTurns(r.turns ?? []))
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [mcp, breakpointId, key]);

  useEffect(() => {
    const onChange = (e: Event) => {
      const d = (e as CustomEvent<{ id: string; lifecycle: string }>).detail;
      if (d?.id === breakpointId) setLifecycle(d.lifecycle);
    };
    window.addEventListener(BREAKPOINT_LIFECYCLE_EVENT, onChange);
    return () => window.removeEventListener(BREAKPOINT_LIFECYCLE_EVENT, onChange);
  }, [breakpointId]);

  const run = (tool: string, args: Record<string, unknown>, after: () => void) => {
    setBusy(true);
    setActionError(null);
    mcp
      .callToolJson<{ error?: string }>(tool, args)
      .then((r) => {
        if (r?.error) throw new Error(r.error);
        after();
      })
      .catch((e: unknown) => setActionError(e instanceof Error ? e.message : String(e)))
      .finally(() => setBusy(false));
  };

  if (error) return <p role="alert">{error}</p>;
  if (!detail) return <p>Loading…</p>;

  const attrs = detail.attributes ?? {};
  const draft = [...turns].reverse().find((t) => t.by === "model")?.draft ?? null;
  const dialogue = detail.dialogue_status ?? "captured";
  const timeline = ["captured", "described", "formulated", "closed"];
  return (
    <section className="bp-inspector" data-spec-id="WID-020" data-testid="breakpoint-inspector">
      <header>
        <h4>
          {detail.id} {detail.title}
        </h4>
        <span data-testid="bp-lifecycle-state">{lifecycle ?? "active"}</span>{" "}
        {/* @implements REQ-101 — the header's lifecycle action is CON-003. */}
        <span data-spec-id="CON-003">
          <BreakpointRowActions breakpointId={breakpointId} title={detail.title} />
        </span>
      </header>
      <div data-testid="bp-context">
        <h5>Context</h5>
        <ul>
          {(["screen", "widget", "element_path", "app", "app_version", "note"] as const).map((k) => (
            <li key={k}>
              {k}: {attrs[k] == null ? "—" : String(attrs[k])}
            </li>
          ))}
        </ul>
        {detail.snapshot != null && <pre style={{ whiteSpace: "pre-wrap" }}>{JSON.stringify(detail.snapshot, null, 2)}</pre>}
        {detail.screenshot_url && <img src={detail.screenshot_url} alt="Captured screenshot" style={{ maxWidth: "100%" }} />}
      </div>
      <div data-testid="bp-candidates">
        <h5>Binding candidates</h5>
        <ul style={{ maxHeight: 320, overflowY: "auto" }}>
          {candidates.map((c) => (
            <CandidateRow
              key={c.target}
              breakpointId={breakpointId}
              c={c}
              open={open === c.target}
              onToggle={() => setOpen((o) => (o === c.target ? null : c.target))}
              onDecided={reload}
            />
          ))}
        </ul>
      </div>
      <div data-testid="bp-transcript">
        <h5>Dialogue</h5>
        <ul>
          {turns.map((t, i) => (
            <li key={i}>
              {t.by}: {t.text}
            </li>
          ))}
        </ul>
        {draft && (
          <div data-testid="bp-draft">
            Draft: {draft.intent} {draft.affected?.length ? `(${draft.affected.join(", ")})` : ""}
          </div>
        )}
        <input
          data-testid="bp-chat-input"
          value={message}
          onChange={(e) => setMessage(e.target.value)}
          onKeyDown={(e) =>
            e.key === "Enter" &&
            message.trim() &&
            run("breakpoint_chat", { id: breakpointId, message: message.trim() }, () => {
              setMessage("");
              reload();
            })
          }
        />
        <button
          type="button"
          className="toolbar-btn"
          data-testid="bp-formulate"
          disabled={busy || !draft || dialogue === "formulated" || dialogue === "closed"}
          onClick={() => run("breakpoint_formulate", { id: breakpointId, by: "human:web" }, reload)}
        >
          Formulate
        </button>
        {actionError && <p role="alert">{actionError}</p>}
      </div>
      <ol data-testid="bp-timeline">
        {timeline.map((s) => (
          <li key={s} aria-current={s === dialogue ? "step" : undefined}>
            {s}
            {s === dialogue ? " ←" : ""}
          </li>
        ))}
        {lifecycle === "obsolete" && <li>obsolete</li>}
      </ol>
    </section>
  );
}
