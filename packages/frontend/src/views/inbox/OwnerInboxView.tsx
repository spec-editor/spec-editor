"use client";

/**
 * @implements SCR-019
 * @implements WID-044
 * @implements WID-045
 * @implements WID-170
 * @implements REQ-062
 * @implements CON-045
 *
 * Registry adapter for the Owner Inbox screen. Inbox row selection stays
 * local to this view; only links to known model elements update the shell's
 * element selection.
 *
 * @implements STE-060
 *
 * Items come from the shared COM-176 selector (`useOwnerInboxItems`,
 * `shell/ownerInboxSelector.ts`) — the same selector the App bar's counter
 * (WID-048) reads its active count from, so this screen's list and that
 * count can never disagree.
 *
 * Row actions (WID-045) are the shared actions module's five handlers
 * (`shell/ownerInboxActions.ts`, COM-177) — the same module and the same
 * client call per action the delivery inspector uses. Which actions a row
 * offers comes from the kind the selector assigned it; this view classifies
 * nothing. Answer needs the owner's text first, so it opens an inline form
 * in the row. After a successful call the row turns into `answered_closed`
 * at once (leaving the active part of the list) and the view calls the
 * selector's `refresh()`, so the App bar counter drops in the same pass,
 * with no page reload. A failed call leaves the row in place and
 * shows the error on it.
 */
import { useEffect, useRef, useState } from "react";
import { useSelection } from "@/shell/selection";
import { requestInboxElementChat } from "@/shell/elementChat";
import { defaultViewForSection } from "@/components/ViewSwitcher";
import { getRegisteredSections } from "@/shell/registry";
import { extractQuestionIds } from "./QuestionText";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementTree } from "@/mcp/elementList";
import {
  OWNER_INBOX_ACTION_HANDLERS,
  OWNER_INBOX_ACTION_LABELS,
  allowedOwnerInboxActions,
  isOwnerInboxActionAvailable,
  type OwnerInboxActionId,
} from "@/shell/ownerInboxActions";
import {
  OWNER_INBOX_FILTER_KIND,
  OWNER_INBOX_KIND_LABELS,
  inboxItemAudience,
  loadOwnerInboxQuestion,
  useOwnerInboxItems,
  type IncomingSignalItem,
  type IncomingSignalState,
  type OwnerInboxSourceItem,
} from "@/shell/ownerInboxSelector";
import {
  OwnerInboxScreen,
  type OwnerInboxIncomingItem,
  type OwnerInboxItem,
} from "@/screens/owner-inbox/OwnerInboxScreen";
import { DutySummaryPanel } from "./DutySummaryPanel";
import { SourceCostPanel } from "./SourceCostPanel";
import { PoolTablePanel } from "./PoolTablePanel";
import { CodeIndexStatusPanel } from "./CodeIndexStatusPanel";
import { HostsHealthPanel } from "./HostsHealthPanel";
import { ModulesPanel } from "./ModulesPanel";
import { ToolUsagePanel } from "./ToolUsagePanel";
import type { InboxAction } from "./inboxDetails";

export interface OwnerInboxViewProps {
  selectedId: string | null;
  onSelect: (id: string) => void;
}

const OPS_SECTION_ID = "ops";

const OPTION_LABELS: Record<string, string> = {
  accept: "Accept as is",
  retry: "Retry analysis",
  not_a_bug: "Not a bug",
};

/** Chip text for a raw option token: known tokens read as words, others capitalised. */
function optionLabel(token: string): string {
  const known = OPTION_LABELS[token];
  if (known) return known;
  const words = token.replace(/_/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** Options that discard work or a finding need a confirm step (CON-065). */
function isDestructiveOption(token: string, refusal: boolean): boolean {
  return token === "reject" || token === "not_a_bug" || token === "deprecate" || (refusal && token === "accept");
}

export function OwnerInboxView({ selectedId: initialSelectedId }: OwnerInboxViewProps) {
  const mcp = useMcp();
  const [selectedId, setSelectedId] = useState<string | null>(initialSelectedId);
  useEffect(() => setSelectedId(initialSelectedId), [initialSelectedId]);
  const {
    items: sourceItems,
    activeCount,
    decisionsCount,
    incoming: rawIncomingSignals = [],
    incomingCount: serverIncomingCount,
    teamCount,
    teamItems,
    refresh,
    pending,
    error: feedError,
  } = useOwnerInboxItems();
  /** `<item id>:<action>` of the call in flight — one at a time. */
  const [busy, setBusy] = useState<string | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  /** Item whose Answer form is open, and the text typed into it. */
  const [answering, setAnswering] = useState<string | null>(null);
  const [answerText, setAnswerText] = useState("");
  /** `<item id>:<option>` whose destructive chip awaits its confirm click. */
  const [confirmingKey, setConfirmingKey] = useState<string | null>(null);
  /** @implements WID-045 — items acted on successfully in this session:
   * shown as answered/closed at once, without waiting for `refresh()`'s
   * round trip (or a page reload) to reclassify them. */
  const [closedIds, setClosedIds] = useState<ReadonlySet<string>>(new Set());
  /** @implements WID-170 — active inline triage form for an Incoming signal. */
  const [incomingForm, setIncomingForm] = useState<{
    signalId: string;
    action: "merge" | "decline" | "ask_sender";
    value: string;
  } | null>(null);
  /** @implements WID-170 — optimistic Incoming signal state updates until refresh lands. */
  const [incomingOverrides, setIncomingOverrides] = useState<
    Record<string, Partial<Pick<IncomingSignalItem, "state" | "mergedInto" | "declineReason" | "changedElements">>>
  >({});
  /** @implements WID-170 — per-signal confirmation notices (e.g. ask sender sent via channel). */
  const [incomingNotices, setIncomingNotices] = useState<Record<string, string>>({});
  const [diagnosticsOpen, setDiagnosticsOpen] = useState(false);
  /** Full texts of the rows opened so far: the feed carries only a first
   * line, the whole question is read once when its row is opened. */
  const [fullTexts, setFullTexts] = useState<Record<string, string>>({});
  // Read the opened Inbox row without publishing its id as an element.
  const openedTruncated = !!selectedId && !!sourceItems.find((i) => i.id === selectedId)?.truncated;
  useEffect(() => {
    if (!selectedId || !openedTruncated) return;
    let live = true;
    loadOwnerInboxQuestion(mcp, selectedId).then(
      (q) => live && setFullTexts((prev) => (prev[selectedId] === q.text ? prev : { ...prev, [selectedId]: q.text })),
      () => {
        // Keep the first line; the row still works without the full text.
      },
    );
    return () => {
      live = false;
    };
  }, [mcp, selectedId, openedTruncated]);

  const { selectElement, setViewMode, navigateTo } = useSelection();
  /** @implements COM-580 @implements REQ-073 — existence comes from the
   * shared lightweight list, independent of feed size and row visibility.
   * Full element reads belong to the element view after navigation. */
  const [knownIds, setKnownIds] = useState<Set<string>>(new Set());
  useEffect(() => {
    let cancelled = false;
    void fetchElementTree<{ elements?: Array<{ id?: string }> }>(mcp).then(
      (result) => {
        if (!cancelled) setKnownIds(new Set((result.elements ?? []).flatMap((element) => element.id ? [element.id] : [])));
      },
      () => {
        if (!cancelled) setKnownIds(new Set());
      },
    );
    return () => {
      cancelled = true;
    };
  }, [mcp]);
  const resolveId = (id: string) =>
    knownIds.has(id)
      ? () => {
          selectElement(id);
          setViewMode(defaultViewForSection("spec"));
        }
      : null;

  const run = async (item: OwnerInboxSourceItem, action: OwnerInboxActionId, text: string) => {
    setBusy(`${item.id}:${action}`);
    setErrors((prev) => {
      const { [item.id]: _dropped, ...rest } = prev;
      return rest;
    });
    try {
      await OWNER_INBOX_ACTION_HANDLERS[action](
        mcp,
        { id: item.id, kind: item.kind, payload: item.actionPayload },
        text,
      );
      setAnswering(null);
      setAnswerText("");
      setClosedIds((prev) => new Set(prev).add(item.id));
      refresh();
    } catch (e: unknown) {
      const message = e instanceof Error ? e.message : `${OWNER_INBOX_ACTION_LABELS[action]} failed`;
      setErrors((prev) => ({ ...prev, [item.id]: message }));
    } finally {
      setBusy(null);
    }
  };

  /** @implements CON-045 — a question about an element opens that element's chat with the product manager. */
  const discussActionFor = (item: OwnerInboxSourceItem): InboxAction[] => {
    const elementId = [item.elementId, ...extractQuestionIds(fullTexts[item.id] ?? item.text)]
      .find((id): id is string => !!id && knownIds.has(id));
    if (!elementId) return [];
    return [
      {
        id: "discuss",
        label: "Discuss",
        disabled: busy !== null,
        onSelect: () => {
          const open = async () => {
            setBusy(`${item.id}:discuss`);
            setErrors((prev) => ({ ...prev, [item.id]: "" }));
            try {
              const question = item.truncated ? (await loadOwnerInboxQuestion(mcp, item.id)).text : item.text;
              await requestInboxElementChat(mcp, elementId, question);
              navigateTo(elementId, defaultViewForSection("spec"));
            } catch (error) {
              setErrors((prev) => ({ ...prev, [item.id]: error instanceof Error ? error.message : "Discuss failed" }));
            } finally {
              setBusy(null);
            }
          };
          void open();
        },
      },
    ];
  };

  /** @implements CON-064 @implements CON-065 — one chip per option; a destructive
   * option asks for one inline confirm click before it is sent. */
  const optionActionsFor = (item: OwnerInboxSourceItem): InboxAction[] => {
    const options = item.options ?? [];
    const chips = options.map((token): InboxAction => {
      const destructive = isDestructiveOption(token, !!item.refusal);
      const confirmKey = `${item.id}:${token}`;
      const confirming = confirmingKey === confirmKey;
      return {
        id: `option:${token}`,
        label: confirming ? `Confirm ${optionLabel(token).toLowerCase()}` : optionLabel(token),
        tip: token,
        secondary: destructive,
        disabled: busy !== null,
        onSelect: () => {
          if (destructive && !confirming) {
            setConfirmingKey(confirmKey);
            return;
          }
          setConfirmingKey(null);
          void run(item, "answer", token);
        },
      };
    });
    if (item.freeTextAllowed) {
      chips.push({
        id: "option:other",
        label: "Other…",
        disabled: busy !== null,
        onSelect: () => {
          setAnswering(item.id);
          setAnswerText("");
        },
      });
    }
    return chips;
  };

  /** @implements CON-067 — 1…9 pick the n-th option, Enter the only option, of the opened question row. */
  const shortcutRef = useRef<(e: KeyboardEvent) => void>(() => {});
  shortcutRef.current = (e) => {
    const t = e.target as HTMLElement | null;
    if (e.metaKey || e.ctrlKey || e.altKey || busy !== null) return;
    if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable)) return;
    const item = sourceItems.find((i) => i.id === selectedId);
    if (!item || closedIds.has(item.id) || item.kind !== "question" || !item.options?.length) return;
    const index = /^[1-9]$/.test(e.key) ? Number(e.key) - 1 : e.key === "Enter" && item.options.length === 1 ? 0 : -1;
    const chip = optionActionsFor(item)[index];
    if (!chip || index >= item.options.length) return;
    e.preventDefault();
    chip.onSelect();
  };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => shortcutRef.current(e);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const actionsFor = (item: OwnerInboxSourceItem): InboxAction[] => [
    ...discussActionFor(item),
    ...(item.kind === "question" && item.options?.length ? optionActionsFor(item) : []),
    ...(item.kind === "question" && item.options?.length ? [] : allowedOwnerInboxActions(item.kind)).map((action) => ({
      id: action,
      label: OWNER_INBOX_ACTION_LABELS[action],
      disabled: busy !== null || !isOwnerInboxActionAvailable(action),
      onSelect: () => {
        if (action === "answer") {
          setAnswering(item.id);
          setAnswerText("");
          return;
        }
        void run(item, action, "");
      },
    })),
  ];

  const answerFormFor = (item: OwnerInboxSourceItem) => {
    if (answering !== item.id) return undefined;
    const submitting = busy === `${item.id}:answer`;
    return (
      <>
        <input
          className="owner-inbox-screen-row-answer-input"
          value={answerText}
          autoFocus
          placeholder="Your answer…"
          disabled={submitting}
          onChange={(e) => setAnswerText(e.target.value)}
          onKeyDown={(e) => {
            e.stopPropagation();
            if (e.key === "Enter" && answerText.trim()) void run(item, "answer", answerText.trim());
            if (e.key === "Escape") setAnswering(null);
          }}
        />
        <button
          type="button"
          className="owner-inbox-screen-row-action"
          disabled={submitting || !answerText.trim()}
          onClick={() => void run(item, "answer", answerText.trim())}
        >
          Send
        </button>
        <button
          type="button"
          className="owner-inbox-screen-row-action"
          disabled={submitting}
          onClick={() => setAnswering(null)}
        >
          Cancel
        </button>
      </>
    );
  };

  /** @implements WID-170 — run an Incoming signal triage action via `triage_incoming_signal` and refresh the single inbox feed. */
  const runIncomingTriage = async (
    signal: IncomingSignalItem,
    action: "accept" | "merge" | "decline" | "ask_sender",
    value = "",
  ) => {
    const trimmed = value.trim();
    if (action !== "accept" && !trimmed) return;
    setBusy(`incoming:${signal.id}:${action}`);
    setErrors((prev) => {
      const { [signal.id]: _dropped, ...rest } = prev;
      return rest;
    });
    const args: Record<string, unknown> = { signal_id: signal.id, action };
    if (action === "merge") args.target_source_id = trimmed;
    if (action === "decline") args.reason = trimmed;
    if (action === "ask_sender") args.question = trimmed;
    try {
      const result = (await mcp.callToolJson<{
        ok?: boolean;
        error?: string;
        state?: IncomingSignalState;
        merged_into?: string;
        decline_reason?: string;
        changed_elements?: string[];
      }>("triage_incoming_signal", args)) ?? {};
      if (result.ok === false) {
        throw new Error(result.error || `Triage action "${action}" failed`);
      }
      setIncomingForm(null);
      if (action === "accept") {
        setIncomingOverrides((prev) => ({
          ...prev,
          [signal.id]: { state: result.state ?? "in_analysis", changedElements: result.changed_elements },
        }));
      } else if (action === "merge") {
        setIncomingOverrides((prev) => ({
          ...prev,
          [signal.id]: { state: result.state ?? "merged", mergedInto: result.merged_into ?? trimmed },
        }));
      } else if (action === "decline") {
        setIncomingOverrides((prev) => ({
          ...prev,
          [signal.id]: { state: result.state ?? "declined", declineReason: result.decline_reason ?? trimmed },
        }));
      } else if (action === "ask_sender") {
        const channelName = signal.channel || "same channel";
        setIncomingNotices((prev) => ({
          ...prev,
          [signal.id]: `Question sent to sender via ${channelName}`,
        }));
        if (result.state) {
          setIncomingOverrides((prev) => ({ ...prev, [signal.id]: { state: result.state } }));
        }
      }
      refresh();
    } catch (e: unknown) {
      const message = e instanceof Error ? e.message : `Triage action "${action}" failed`;
      setErrors((prev) => ({ ...prev, [signal.id]: message }));
    } finally {
      setBusy(null);
    }
  };

  /** @implements WID-170 — triage actions available for an Incoming signal based on its current state. */
  const incomingActionsFor = (signal: IncomingSignalItem): InboxAction[] => {
    const canTriage = signal.state === "new";
    const canAskSender = signal.state === "new" || signal.state === "in_analysis";
    const actions: InboxAction[] = [];
    if (canTriage) {
      actions.push(
        {
          id: "triage:accept",
          label: "Accept as source",
          disabled: busy !== null,
          onSelect: () => {
            setIncomingForm(null);
            void runIncomingTriage(signal, "accept");
          },
        },
        {
          id: "triage:merge",
          label: "Merge",
          disabled: busy !== null,
          onSelect: () => {
            const suggested = signal.looksLike ?? signal.relatedSources?.[0] ?? "";
            setIncomingForm({ signalId: signal.id, action: "merge", value: suggested });
          },
        },
        {
          id: "triage:decline",
          label: "Decline",
          secondary: true,
          disabled: busy !== null,
          onSelect: () => {
            setIncomingForm({ signalId: signal.id, action: "decline", value: "" });
          },
        },
      );
    }
    if (canAskSender) {
      actions.push({
        id: "triage:ask_sender",
        label: "Ask sender",
        disabled: busy !== null,
        onSelect: () => {
          setIncomingForm({ signalId: signal.id, action: "ask_sender", value: "" });
        },
      });
    }
    return actions;
  };

  /** @implements WID-170 — inline/panel form for Merge, Decline with reason, or Ask sender. */
  const incomingFormFor = (signal: IncomingSignalItem) => {
    if (!incomingForm || incomingForm.signalId !== signal.id) return undefined;
    const { action, value } = incomingForm;
    const submitting = busy === `incoming:${signal.id}:${action}`;
    const config =
      action === "merge"
        ? {
            inputTestId: "incoming-triage-merge-input",
            placeholder: "Target source ID (e.g. SRC-112)",
            submitLabel: "Merge into source",
          }
        : action === "decline"
          ? {
              inputTestId: "incoming-triage-decline-input",
              placeholder: "Reason for declining…",
              submitLabel: "Confirm decline",
            }
          : {
              inputTestId: "incoming-triage-ask-input",
              placeholder: `Question for sender via ${signal.channel || "same channel"}…`,
              submitLabel: "Send to sender",
            };
    return (
      <>
        <input
          className="owner-inbox-screen-row-answer-input"
          data-testid={config.inputTestId}
          value={value}
          autoFocus
          placeholder={config.placeholder}
          disabled={submitting}
          onChange={(e) => setIncomingForm({ signalId: signal.id, action, value: e.target.value })}
          onKeyDown={(e) => {
            e.stopPropagation();
            if (e.key === "Enter" && value.trim()) void runIncomingTriage(signal, action, value);
            if (e.key === "Escape") setIncomingForm(null);
          }}
        />
        <button
          type="button"
          className="owner-inbox-screen-row-action"
          data-testid="incoming-triage-submit"
          disabled={submitting || !value.trim()}
          onClick={() => void runIncomingTriage(signal, action, value)}
        >
          {config.submitLabel}
        </button>
        <button
          type="button"
          className="owner-inbox-screen-row-action"
          disabled={submitting}
          onClick={() => setIncomingForm(null)}
        >
          Cancel
        </button>
      </>
    );
  };

  /** @implements WID-170 — project Incoming signals from the single inbox response with local triage state. */
  const incomingItems: OwnerInboxIncomingItem[] = rawIncomingSignals.map((raw) => {
    const override = raw.state === "new" ? incomingOverrides[raw.id] : undefined;
    const merged: IncomingSignalItem = override
      ? {
          ...raw,
          ...override,
          active: (override.state ?? raw.state) === "new",
        }
      : raw;
    return {
      ...merged,
      actions: incomingActionsFor(merged),
      actionForm: incomingFormFor(merged),
      actionNotice: incomingNotices[merged.id],
      actionError: errors[merged.id],
    };
  });
  const optimisticallyTriagedNew = rawIncomingSignals.filter(
    (raw) => raw.state === "new" && incomingOverrides[raw.id]?.state && incomingOverrides[raw.id]?.state !== "new",
  ).length;
  const effectiveIncomingCount =
    serverIncomingCount !== undefined
      ? Math.max(0, serverIncomingCount - optimisticallyTriagedNew)
      : incomingItems.filter((s) => s.active).length;

  /** @implements WID-044 @implements WID-045 — one list of all five kinds; a
   * resolved row turns answered/closed at once, which the WID-046 default
   * filter keeps out of the active part of the list. */
  const toScreenItems = (rows: OwnerInboxSourceItem[]): OwnerInboxItem[] => rows
    .map((item): OwnerInboxSourceItem => (closedIds.has(item.id)
      ? { ...item, kind: "answered_closed", status: item.kind === "gate" ? "closed" : "answered" }
      : item))
    .map((item) => ({
      id: item.id,
      kind: OWNER_INBOX_KIND_LABELS[item.kind],
      status: item.status,
      text: fullTexts[item.id] ?? item.text,
      options: item.options,
      rule: item.rule,
      boundary: item.boundary,
      proposal: item.proposal,
      refusal: item.refusal,
      history: item.history,
      title: item.title,
      audience: inboxItemAudience(item),
      filterKind: OWNER_INBOX_FILTER_KIND[item.kind],
      sourceKind: item.sourceKind,
      handled: item.handled,
      sourceLabel: item.sourceLabel,
      elementIds: item.elementIds,
      source: item.sourceLabel ? { label: item.sourceLabel } : undefined,
      timestamp: item.timestamp,
      // @implements CON-148 — unknown spend or feature stays undefined, so the row shows a dash, not 0.
      cost: typeof item.costUsd === "number" ? `$${item.costUsd.toFixed(2)}` : undefined,
      feature: item.feature,
      actions: actionsFor(item),
      actionForm: answerFormFor(item),
      actionError: errors[item.id],
    }));
  const items = toScreenItems(sourceItems);
  /** @implements WID-046 — the team rows the «Team questions (N)» chip lists. */
  const teamRows = toScreenItems(teamItems);
  return (
    <div className="owner-inbox-view" data-testid="view-inbox" data-spec-id="SCR-019">
      {/* @implements COM-356 — render_duty_summary lives in the Inbox header only. */}
      <header className="owner-inbox-header" data-testid="inbox-header">
        <DutySummaryPanel />
        {/* @implements COM-1828, CON-139 — duty reports are log records, listed in the Ops feed; this link opens it. */}
        {getRegisteredSections().some((s) => s.id === OPS_SECTION_ID && s.views.length > 0) && (
          <a
            href="#"
            data-testid="inbox-ops-feed-link"
            onClick={(e) => {
              e.preventDefault();
              setViewMode(defaultViewForSection(OPS_SECTION_ID));
            }}
          >
            Duty reports in the Ops feed
          </a>
        )}
        <details className="owner-inbox-diagnostics" open={diagnosticsOpen}
          onToggle={(event) => setDiagnosticsOpen(event.currentTarget.open)}>
          <summary>System status and usage</summary>
          {diagnosticsOpen && <>
            <SourceCostPanel />
            <PoolTablePanel ready={!pending} />
            <CodeIndexStatusPanel />
            <HostsHealthPanel />
            <ModulesPanel />
            <ToolUsagePanel />
          </>}
        </details>
      </header>
      {/* @implements CON-086 @implements WID-114 — header owner count is the server's owner-audience count, off the same selector as the Inbox tile count. */}
      {/* @implements CON-168 — «Nothing is waiting» and zero counts only after the `inbox` call answered. */}
      {feedError ? (
        <div data-testid="inbox-load-error"><ErrorBanner message={`inbox: ${feedError}`} onRetry={refresh} /></div>
      ) : pending ? (
        <LoadingState source="inbox" onRetry={refresh} />
      ) : (
      <OwnerInboxScreen
        items={items}
        ownerCount={activeCount}
        decisionsCount={decisionsCount ?? activeCount}
        incomingItems={incomingItems}
        incomingCount={effectiveIncomingCount}
        teamItems={teamRows}
        teamCount={teamCount}
        initialSelectedId={selectedId}
        onSelectionChange={setSelectedId}
        resolveId={resolveId}
        onOpenElement={(id) => { if (knownIds.has(id)) { selectElement(id); setViewMode(defaultViewForSection("spec")); } }}
      />
      )}
    </div>
  );
}
