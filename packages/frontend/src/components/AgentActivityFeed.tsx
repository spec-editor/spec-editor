"use client";

/**
 * @implements WID-050
 *
 * Log tab of the Agents inspector (SCR-014): renders the typed activity
 * feed (`ActivityEntry[]`, already folded by `projectActivityFeed` in
 * `domain/agent-activity.ts`) instead of raw text. Each entry type gets its
 * own icon/header/styling; an `action` entry renders its `result` collapsed
 * underneath the call. Reads the "trajectory / details" mode from the T1
 * store (`shell/activityViewMode.ts`, via `useActivityViewMode`) so this
 * feed and the `ActivityViewModeToggle` (CON-017) above it always agree on
 * how much of each entry to show without a prop threaded between them.
 */
import { useCallback, useEffect, useLayoutEffect, useRef } from "react";
import { ActivityViewModeToggle } from "@/components/ActivityViewModeToggle";
import { EmptyState } from "@/components/ui";
import type { ActionActivityEntry, ActivityEntry } from "@/domain/agent-activity";
import { useActivityViewMode, type ActivityViewMode } from "@/shell/activityViewMode";
import { uiText } from "@/config/uiPresentation";

export interface AgentActivityFeedProps {
  agentId: string;
  entries: readonly ActivityEntry[];
  className?: string;
  /**
   * When true, a newly appended entry only pulls the list along if the user
   * was already at (or near) the bottom — scrolling up first opts out of
   * auto-scroll until they scroll back down (WID-067). Defaults to false,
   * which always scrolls to the bottom on append, unchanged from WID-050's
   * original behavior.
   */
  stickToBottomOnly?: boolean;
}

const TYPE_ICON: Record<ActivityEntry["type"], string> = {
  thought: "\u{1F4AD}", // 💭
  action: "\u{1F527}", // 🔧
  elicitation: "\u{2753}", // ❓
  response: "\u{1F4AC}", // 💬
  error: "\u{26A0}\u{FE0F}", // ⚠️
};

/** Exported for `components/Agents/Log.tsx`'s level filter, so its options
 * share this one wording with the feed's own entry headers. */
export const TYPE_LABEL: Record<ActivityEntry["type"], string> = {
  thought: uiText("activityKind_thought"),
  action: uiText("activityKind_action"),
  elicitation: uiText("activityKind_elicitation"),
  response: uiText("activityKind_response"),
  error: uiText("activityKind_error"),
};

function formatTime(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleTimeString();
}

function truncate(text: string, max = 140): string {
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

function formatJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function headerTitle(entry: ActivityEntry): string {
  if (entry.type === "action") return `${TYPE_LABEL.action}: ${entry.toolName || "?"}`;
  return TYPE_LABEL[entry.type];
}

function summaryOf(entry: ActivityEntry): string {
  switch (entry.type) {
    case "thought":
      return truncate(entry.text);
    case "response":
      return truncate(entry.text);
    case "elicitation":
      return truncate(entry.prompt);
    case "error":
      return truncate(entry.message);
    case "action":
      return entry.result
        ? entry.result.errorMessage
          ? uiText("activityActionError", { message: truncate(entry.result.errorMessage) })
          : uiText("activityDone")
        : uiText("activityRunning");
  }
}

/**
 * An action's result is always rendered collapsed together with its call
 * (WID-050's own requirement), independent of the trajectory/details mode
 * (CON-017), which only controls how much of the call's own content — its
 * args — is shown inline.
 */
function ActionEntryBody({ entry, mode }: { entry: ActionActivityEntry; mode: ActivityViewMode }) {
  return (
    <div className="activity-entry-action">
      {mode === "details" && entry.args && (
        <pre className="activity-entry-pre activity-entry-args">{formatJson(entry.args)}</pre>
      )}
      {entry.result ? (
        <details className="activity-entry-collapsible activity-entry-result">
          <summary>
            {uiText("activityResult")}{entry.result.ephemeral ? ` ${uiText("activityResultEphemeral")}` : ""}
            {entry.result.errorMessage ? `: ${uiText("activityResultError")}` : ""}
          </summary>
          {entry.result.errorMessage && (
            <p className="activity-entry-text activity-entry-error-text">{entry.result.errorMessage}</p>
          )}
          {entry.result.output !== undefined && (
            <pre className="activity-entry-pre">{formatJson(entry.result.output)}</pre>
          )}
        </details>
      ) : (
        <p className="activity-entry-pending">{uiText("activityRunning")}</p>
      )}
    </div>
  );
}

function ActivityEntryBody({ entry, mode }: { entry: ActivityEntry; mode: ActivityViewMode }) {
  if (entry.type === "action") {
    return <ActionEntryBody entry={entry} mode={mode} />;
  }

  if (mode === "trajectory") {
    return <p className="activity-entry-summary">{summaryOf(entry)}</p>;
  }

  switch (entry.type) {
    case "thought":
    case "response":
      return <p className="activity-entry-text">{entry.text}</p>;
    case "elicitation":
      return <p className="activity-entry-text">{entry.prompt}</p>;
    case "error":
      return (
        <div className="activity-entry-error">
          <p className="activity-entry-text">{entry.message}</p>
          {entry.stack && (
            <details className="activity-entry-collapsible">
              <summary>{uiText("activityCallStack")}</summary>
              <pre className="activity-entry-pre">{entry.stack}</pre>
            </details>
          )}
        </div>
      );
  }
}

interface ScrollAnchor {
  /** Index into `entries` of the topmost (partially) visible row. */
  index: number;
  /** Its distance, in pixels, from the container's own top edge. */
  offset: number;
}

/**
 * @implements CON-017
 *
 * Keeps the feed's scroll position on the same entry across a
 * trajectory/details switch. Entries render at different heights per mode
 * (a "details" thought is many lines, its "trajectory" summary is one), so
 * a plain `scrollTop` carried over as-is would drift off the entry the user
 * was reading. Instead the topmost visible entry ("anchor") and its pixel
 * offset from the list's top edge are tracked continuously via a scroll
 * listener; once the new mode has rendered, that same entry (matched by its
 * position in `entries`, stable across a mode switch since it doesn't
 * reorder or drop rows) is re-measured and the container is scrolled so it
 * sits at the same offset again. New entries appended in an unchanged mode
 * keep the prior auto-scroll-to-bottom behavior. Not using any list
 * virtualization here, so every entry has a real DOM row to measure.
 */
function useActivityFeedScroll(
  entries: readonly ActivityEntry[],
  mode: ActivityViewMode,
  stickToBottomOnly = false,
) {
  const containerRef = useRef<HTMLDivElement>(null);
  const anchorRef = useRef<ScrollAnchor | null>(null);
  const prevMode = useRef(mode);
  const prevCount = useRef(entries.length);
  const nearBottomRef = useRef(true);

  const captureAnchor = useCallback(() => {
    const el = containerRef.current;
    if (!el) return;
    const containerTop = el.getBoundingClientRect().top;
    nearBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
    const rows = el.querySelectorAll<HTMLElement>(".activity-entry");
    for (let index = 0; index < rows.length; index += 1) {
      const rect = rows[index].getBoundingClientRect();
      if (rect.bottom > containerTop) {
        anchorRef.current = { index, offset: rect.top - containerTop };
        return;
      }
    }
  }, []);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    el.addEventListener("scroll", captureAnchor, { passive: true });
    return () => el.removeEventListener("scroll", captureAnchor);
  }, [captureAnchor]);

  useLayoutEffect(() => {
    const el = containerRef.current;
    if (el) {
      const modeChanged = prevMode.current !== mode;
      const anchor = anchorRef.current;
      if (modeChanged && anchor && anchor.index < entries.length) {
        const rows = el.querySelectorAll<HTMLElement>(".activity-entry");
        const target = rows[anchor.index];
        if (target) {
          const containerTop = el.getBoundingClientRect().top;
          const targetTop = target.getBoundingClientRect().top;
          el.scrollTop += targetTop - containerTop - anchor.offset;
        }
      } else if (!modeChanged && entries.length > prevCount.current) {
        if (!stickToBottomOnly || nearBottomRef.current) {
          el.scrollTop = el.scrollHeight;
        }
      }
    }
    prevMode.current = mode;
    prevCount.current = entries.length;
    captureAnchor();
  }, [entries.length, mode, captureAnchor, stickToBottomOnly]);

  return containerRef;
}

export function AgentActivityFeed({
  agentId,
  entries,
  className,
  stickToBottomOnly = false,
}: AgentActivityFeedProps) {
  const { mode } = useActivityViewMode(agentId);
  const containerRef = useActivityFeedScroll(entries, mode, stickToBottomOnly);

  return (
    <div
      className={`agent-activity-feed ${className || ""}`}
      data-spec-id="WID-050"
      data-testid="agent-activity-feed"
    >
      <ActivityViewModeToggle agentId={agentId} />
      {entries.length === 0 ? (
        <EmptyState message={uiText("activityEmpty")} />
      ) : (
        <div
          className="agent-activity-feed-list"
          ref={containerRef}
          role="log"
          aria-live="polite"
          data-testid="agent-activity-feed-list"
        >
          {entries.map((entry) => (
            <div
              key={entry.eventId}
              className={`activity-entry activity-entry-${entry.type}`}
              data-testid={`activity-entry-${entry.eventId}`}
            >
              <div className="activity-entry-header">
                <span className="activity-entry-icon" aria-hidden="true">
                  {TYPE_ICON[entry.type]}
                </span>
                <span className="activity-entry-title">{headerTitle(entry)}</span>
                <time className="activity-entry-time" dateTime={entry.timestamp}>
                  {formatTime(entry.timestamp)}
                </time>
              </div>
              <ActivityEntryBody entry={entry} mode={mode} />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
