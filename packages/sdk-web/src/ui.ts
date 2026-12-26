import type { RectLike } from "./dom-types.ts";
import type {
  BoostAccountEntry,
  BoostAccountSummary,
  BoostConfig,
  BoostDeliveryEstimate,
  BoostPayoutRequestResult,
  BoostReallocateResult,
  BoostSubmitResult,
  CaptureResult,
  FeedbackRequestItem,
  FeedbackVoteResult,
} from "./types.ts";

const HOST_ID = "spec-editor-sdk-host";

const STYLE = `
:host { all: initial; }
* { box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
.outline {
  position: fixed; z-index: 2147483000; pointer-events: none;
  border: 2px solid #6d5efc; background: rgba(109, 94, 252, 0.12);
  border-radius: 3px; display: none; transition: all 60ms ease-out;
}
.outline-label {
  position: fixed; z-index: 2147483002; pointer-events: none; display: none;
  background: #6d5efc; color: #fff; border-radius: 3px; padding: 1px 6px;
  font-size: 11px; line-height: 1.5; white-space: nowrap;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.fab {
  position: fixed; right: 20px; bottom: 20px; z-index: 2147483001;
  width: 48px; height: 48px; border-radius: 50%; border: none; cursor: pointer;
  background: #1f1147; color: #fff; font-size: 20px; line-height: 1;
  box-shadow: 0 2px 8px rgba(0,0,0,0.35); pointer-events: auto;
}
.fab[aria-pressed="true"] { background: #6d5efc; }
.fab:focus-visible { outline: 2px solid #6d5efc; outline-offset: 2px; }
.toast {
  position: fixed; right: 20px; bottom: 80px; z-index: 2147483001;
  min-width: 260px; max-width: 340px; background: #1f1147; color: #fff;
  border-radius: 10px; padding: 12px 14px; box-shadow: 0 4px 16px rgba(0,0,0,0.35);
  font-size: 13px; line-height: 1.4; pointer-events: auto;
}
.toast[hidden] { display: none; }
.toast .title { font-weight: 600; margin-bottom: 6px; }
.toast .hint { opacity: 0.7; font-size: 11px; margin-top: 6px; }
.toast input {
  width: 100%; box-sizing: border-box; border-radius: 6px; border: 1px solid #4a3f8a;
  background: #2a1f5e; color: #fff; padding: 6px 8px; font-size: 13px; margin-top: 4px;
}
.toast input:focus-visible { outline: 2px solid #6d5efc; }
.toast a { color: #b7a9ff; text-decoration: underline; }
.toast.error { background: #5e1f2a; }
.toast.offline { background: #5e4a1f; }
.toast .close {
  position: absolute; top: 6px; right: 8px; background: none; border: none; color: #fff;
  opacity: 0.6; cursor: pointer; font-size: 13px;
}
.toast .actions { display: flex; gap: 8px; margin-top: 8px; }
.toast .actions button {
  flex: 1; border-radius: 6px; border: 1px solid #4a3f8a; cursor: pointer;
  background: #2a1f5e; color: #fff; padding: 5px 10px; font-size: 12px;
}
.toast .actions button.primary { background: #6d5efc; border-color: #6d5efc; }
.toast .actions button:focus-visible { outline: 2px solid #b7a9ff; outline-offset: 1px; }
.toast .disclosure {
  background: rgba(255, 255, 255, 0.08); border: 1px solid #4a3f8a;
  border-radius: 6px; padding: 8px 10px; margin: 8px 0 4px; font-size: 11px; line-height: 1.45;
}
.toast .disclosure .disclosure-heading { font-weight: 600; margin-bottom: 4px; }
.toast .disclosure dl { margin: 4px 0 0; }
.toast .disclosure dt { opacity: 0.7; font-size: 10px; text-transform: uppercase; margin-top: 3px; }
.toast .disclosure dd { margin: 0; word-break: break-word; }
.toast .request-list, .toast .suggestions {
  margin: 8px 0; display: flex; flex-direction: column; gap: 6px;
}
.toast .request-list {
  max-height: min(320px, 50vh); overflow-y: auto; overscroll-behavior: contain; padding-right: 4px;
}
.toast .suggestions {
  background: rgba(255, 255, 255, 0.06); border: 1px solid #4a3f8a;
  border-radius: 6px; padding: 8px;
}
.toast .suggestions-heading { font-size: 11px; opacity: 0.8; font-weight: 600; }
.toast .request-item, .toast .suggestion-item {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  background: rgba(255, 255, 255, 0.05); border-radius: 6px; padding: 6px 8px;
  flex-shrink: 0;
}
.toast .request-item.votable { cursor: pointer; transition: background 120ms ease; }
.toast .request-item.votable:hover { background: rgba(109, 94, 252, 0.22); }
.toast .request-meta { display: flex; flex-direction: column; gap: 2px; min-width: 0; flex: 1; }
.toast .request-title, .toast .suggestion-title { font-size: 12px; word-break: break-word; }
.toast .request-state { font-size: 10px; opacity: 0.7; text-transform: uppercase; }
.toast .request-metrics {
  display: flex; flex-wrap: wrap; gap: 6px; font-size: 10px; opacity: 0.8; margin-top: 2px;
}
.toast .request-votes, .toast .suggestion-votes { font-size: 11px; opacity: 0.85; white-space: nowrap; }
.toast .vote-btn {
  border-radius: 6px; border: 1px solid #4a3f8a; cursor: pointer;
  background: #2a1f5e; color: #fff; padding: 3px 8px; font-size: 11px; white-space: nowrap;
}
.toast .vote-btn:disabled { opacity: 0.55; cursor: default; }
.toast .boost-btn {
  border-radius: 6px; border: 1px solid #6d5efc; cursor: pointer;
  background: #6d5efc; color: #fff; padding: 3px 8px; font-size: 11px; white-space: nowrap;
}
.toast .boost-btn:focus-visible { outline: 2px solid #b7a9ff; outline-offset: 1px; }
.toast .boost-subtitle { font-size: 12px; opacity: 0.9; margin-bottom: 6px; word-break: break-word; }
.toast .boost-channel { font-size: 10px; opacity: 0.75; margin-bottom: 6px; }
.toast .boost-mode-label {
  font-size: 11px; background: rgba(109, 94, 252, 0.2); border: 1px solid #4a3f8a;
  border-radius: 6px; padding: 5px 8px; margin-bottom: 8px;
}
.toast .boost-slider-section { margin: 8px 0; }
.toast .boost-slider-header {
  display: flex; align-items: center; justify-content: space-between; font-size: 12px; margin-bottom: 4px;
}
.toast .boost-amount-value { font-weight: 600; color: #d6ceff; }
.toast input[type="range"].boost-slider {
  width: 100%; margin: 4px 0; padding: 0; border: none; background: transparent; accent-color: #6d5efc;
}
.toast .boost-delivery {
  font-size: 12px; background: rgba(255, 255, 255, 0.06); border-radius: 6px;
  padding: 6px 8px; margin-top: 6px;
}
.toast .boost-status, .toast .account-status { font-size: 11px; color: #c7f0d8; margin-top: 6px; }
.toast .boost-account {
  margin-top: 10px; padding-top: 8px; border-top: 1px solid #4a3f8a; font-size: 11px;
}
.toast .account-heading { font-weight: 600; font-size: 12px; margin-bottom: 4px; }
.toast .account-balance { font-weight: 600; color: #d6ceff; margin-bottom: 2px; }
.toast .account-totals { opacity: 0.75; margin-bottom: 6px; }
.toast .account-history {
  display: flex; flex-direction: column; gap: 4px; max-height: 120px; overflow-y: auto; margin-bottom: 8px;
}
.toast .account-entry {
  display: flex; justify-content: space-between; gap: 6px;
  background: rgba(255, 255, 255, 0.05); border-radius: 5px; padding: 4px 6px;
}
.toast .account-actions { display: flex; flex-direction: column; gap: 6px; }
.toast .account-reallocate-row { display: flex; gap: 6px; align-items: center; }
.toast select.account-select {
  flex: 1; min-width: 0; border-radius: 6px; border: 1px solid #4a3f8a;
  background: #2a1f5e; color: #fff; padding: 4px 6px; font-size: 11px;
}
.toast .account-action-btn {
  border-radius: 6px; border: 1px solid #4a3f8a; cursor: pointer;
  background: #2a1f5e; color: #fff; padding: 4px 8px; font-size: 11px; white-space: nowrap;
}
.toast .account-action-btn.primary { background: #6d5efc; border-color: #6d5efc; }
.toast .add-own-btn {
  width: 100%; border-radius: 6px; border: 1px solid #6d5efc; cursor: pointer;
  background: #6d5efc; color: #fff; padding: 6px 10px; font-size: 12px; margin-top: 6px;
}
`;

export interface FirstRemarkDisclosure {
  endpoint: string;
  product: string;
  route: string;
  title: string;
  element: string;
  remark?: string;
}

// @implements COM-3004
export interface ComposeNoteOptions {
  /** Queries or filters existing requests of other users that match what the user typed. */
  onSuggest?: (query: string) => Promise<FeedbackRequestItem[]> | FeedbackRequestItem[];
  /** Records a vote for a suggested request instead of creating a new request. */
  onVoteSuggestion?: (request: FeedbackRequestItem) => Promise<FeedbackVoteResult | null>;
  /** Whether voting is enabled (defaults to true when onVoteSuggestion is provided). */
  voteEnabled?: boolean | (() => boolean);
  /** Ids of requests already voted by the current user. */
  votedIds?: ReadonlySet<string>;
  /** Optional custom heading (defaults to "Describe this breakpoint"). */
  heading?: string;
  /** Optional custom input placeholder. */
  placeholder?: string;
}

// @implements COM-3003
// @implements COM-3004
// @implements COM-3087
export interface FeedbackPanelOptions {
  requests: FeedbackRequestItem[];
  requestListEnabled?: boolean;
  voteEnabled?: boolean;
  votedIds?: ReadonlySet<string>;
  onVote?: (request: FeedbackRequestItem) => Promise<FeedbackVoteResult | null>;
  /** Boost configuration; Boost controls stay hidden unless enabled and a payment channel is set. */
  boostConfig?: BoostConfig | null;
  /** Explicit toggle override (false hides Boost even if boostConfig.enabled is true). */
  boostEnabled?: boolean;
  /** Called when the user clicks the Boost button after voting on a request. */
  onBoost?: (request: FeedbackRequestItem) => void;
  onPickElement?: () => void;
  onAddOwn: () => void;
  onClose?: () => void;
}

// @implements COM-3087
export interface BoostDialogOptions {
  request: FeedbackRequestItem;
  config: BoostConfig;
  /** Requests the user may reallocate returned internal-account balance onto. */
  availableRequests?: FeedbackRequestItem[];
  /** Current user's internal account (boosts, returned amounts, available balance). */
  account?: BoostAccountSummary | null;
  /** Computes or fetches the delivery time estimate for a given slider amount. */
  onEstimate: (
    request: FeedbackRequestItem,
    amount: number,
  ) => Promise<BoostDeliveryEstimate> | BoostDeliveryEstimate;
  /** Submits a boost through the owner's configured payment channel. */
  onSubmitBoost?: (
    request: FeedbackRequestItem,
    amount: number,
    estimate: BoostDeliveryEstimate | null,
  ) => Promise<BoostSubmitResult | null | void>;
  /** Applies returned balance from the internal account to another request. */
  onReallocate?: (
    targetRequestId: string,
    amount: number,
  ) => Promise<BoostReallocateResult | null | void>;
  /** Asks the product owner to pay out available balance from the internal account. */
  onRequestPayout?: (
    amount: number,
  ) => Promise<BoostPayoutRequestResult | null | void>;
  /** Optional loader to fetch or refresh the user's internal account. */
  onLoadAccount?: () => Promise<BoostAccountSummary | null>;
  onClose?: () => void;
}

// @implements COM-3087
export function isBoostAvailable(
  config?: BoostConfig | null,
  enabledOverride?: boolean,
): boolean {
  if (enabledOverride === false) return false;
  if (!config || config.enabled !== true) return false;
  const channel = config.payment_channel;
  return Boolean(channel && typeof channel.provider === "string" && channel.provider.trim().length > 0);
}

// @implements COM-3087
export function formatBoostAmount(amount: number, currency = "USD"): string {
  const safe = Math.max(0, amount);
  const formatted = Number.isInteger(safe) ? `${safe}` : safe.toFixed(2);
  if (currency.toUpperCase() === "USD") return `$${formatted}`;
  return `${formatted} ${currency.toUpperCase()}`;
}

// @implements COM-3003
export function formatElapsedTime(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${total}s`;
  const minutes = Math.floor(total / 60);
  const remSeconds = total % 60;
  if (minutes < 60) {
    return remSeconds > 0 ? `${minutes}m ${remSeconds}s` : `${minutes}m`;
  }
  const hours = Math.floor(minutes / 60);
  const remMinutes = minutes % 60;
  if (hours < 24) {
    return remMinutes > 0 ? `${hours}h ${remMinutes}m` : `${hours}h`;
  }
  const days = Math.floor(hours / 24);
  const remHours = hours % 24;
  return remHours > 0 ? `${days}d ${remHours}h` : `${days}d`;
}

// @implements COM-3003
export function formatPipelineCost(costUsd: number): string {
  const safe = Math.max(0, costUsd);
  if (safe === 0) return "$0.00";
  if (safe < 0.01) return `$${safe.toFixed(4)}`;
  return `$${safe.toFixed(2)}`;
}

export interface SdkUiOptions {
  showButton: boolean;
  onButtonToggle: () => void;
}

/** All injected UI lives inside a Shadow DOM host so product CSS never leaks in or out. */
export class SdkUi {
  readonly host: HTMLElement;
  private readonly shadow: ShadowRoot;
  private readonly outlineEl: HTMLDivElement;
  private readonly outlineLabelEl: HTMLDivElement;
  private readonly fabEl: HTMLButtonElement;
  private readonly doc: Document;
  private readonly toastEl: HTMLDivElement;
  private dismissTimer: ReturnType<typeof setTimeout> | undefined;

  constructor(doc: Document, options: SdkUiOptions) {
    this.doc = doc;
    // Single idempotent mount: drop any pre-existing host left behind by a
    // prior instance (whose destroy never ran) or foreign markup before
    // attaching our shadow root, so the page carries exactly one widget host.
    doc.getElementById(HOST_ID)?.remove();
    this.host = doc.createElement("div");
    this.host.id = HOST_ID;
    this.host.style.cssText = "position:fixed;top:0;left:0;width:0;height:0;pointer-events:none;z-index:2147483000;";
    this.shadow = this.host.attachShadow({ mode: "open" });

    const style = doc.createElement("style");
    style.textContent = STYLE;
    this.shadow.appendChild(style);

    this.outlineEl = doc.createElement("div");
    this.outlineEl.className = "outline";
    this.outlineEl.setAttribute("aria-hidden", "true");
    this.shadow.appendChild(this.outlineEl);

    this.outlineLabelEl = doc.createElement("div");
    this.outlineLabelEl.className = "outline-label";
    this.outlineLabelEl.setAttribute("aria-hidden", "true");
    this.shadow.appendChild(this.outlineLabelEl);

    this.fabEl = doc.createElement("button");
    this.fabEl.className = "fab";
    this.fabEl.type = "button";
    this.fabEl.title = "Report a breakpoint";
    this.fabEl.setAttribute("aria-label", "Report a breakpoint");
    this.fabEl.setAttribute("aria-pressed", "false");
    this.fabEl.textContent = "⊕"; // circled plus
    this.fabEl.hidden = !options.showButton;
    this.fabEl.addEventListener("click", () => options.onButtonToggle());
    this.shadow.appendChild(this.fabEl);

    this.toastEl = doc.createElement("div");
    this.toastEl.className = "toast";
    this.toastEl.setAttribute("role", "status");
    this.toastEl.setAttribute("aria-live", "polite");
    this.toastEl.hidden = true;
    this.shadow.appendChild(this.toastEl);

    doc.documentElement.appendChild(this.host);
  }

  setButtonPressed(pressed: boolean): void {
    this.fabEl.setAttribute("aria-pressed", pressed ? "true" : "false");
  }

  /**
   * Highlights the hovered element. `specId` — the `data-spec-id` of the
   * element being outlined — is rendered as a badge just above it, so the
   * reporter sees *which* element id a capture here would bind to before
   * clicking.
   */
  showOutline(rect: RectLike | null, specId?: string | null): void {
    if (!rect) {
      this.outlineEl.style.display = "none";
      this.outlineLabelEl.style.display = "none";
      return;
    }
    this.outlineEl.style.display = "block";
    this.outlineEl.style.left = `${rect.x}px`;
    this.outlineEl.style.top = `${rect.y}px`;
    this.outlineEl.style.width = `${rect.width}px`;
    this.outlineEl.style.height = `${rect.height}px`;

    if (!specId) {
      this.outlineLabelEl.style.display = "none";
      return;
    }
    this.outlineLabelEl.textContent = specId;
    this.outlineLabelEl.style.display = "block";
    this.outlineLabelEl.style.left = `${rect.x}px`;
    this.outlineLabelEl.style.top = `${Math.max(0, rect.y - 20)}px`;
  }

  // @implements COM-2998
  private renderDisclosureBlock(disclosure: FirstRemarkDisclosure): HTMLDivElement {
    const box = this.doc.createElement("div");
    box.className = "disclosure";
    box.setAttribute("data-disclosure", "first-remark");

    const heading = this.doc.createElement("div");
    heading.className = "disclosure-heading";
    heading.textContent = "Before sending your first remark";
    box.appendChild(heading);

    const list = this.doc.createElement("dl");
    const addRow = (label: string, value: string) => {
      const dt = this.doc.createElement("dt");
      dt.textContent = label;
      const dd = this.doc.createElement("dd");
      dd.textContent = value;
      list.appendChild(dt);
      list.appendChild(dd);
    };

    addRow("Sent to", disclosure.endpoint);
    addRow("Product", disclosure.product);
    addRow("Page", disclosure.title ? `${disclosure.title} (${disclosure.route})` : disclosure.route);
    addRow("Pointed element", disclosure.element);
    addRow("Remark text", disclosure.remark ? disclosure.remark : "Your remark text");

    box.appendChild(list);
    return box;
  }

  /**
   * Shows the note-composing toast and resolves once the reporter acts:
   * **Submit** (button or Enter) resolves the note text — possibly `""` —
   * and the frame is sent; **Cancel** (button or Esc) resolves `null` and
   * nothing is ever posted.
   *
   * When `disclosure` is supplied (before the user's first remark), the
   * toast displays where the remark is sent and which fields are included;
   * nothing is transmitted until the user confirms via Submit/Enter.
   *
   * There is deliberately no timeout and no send-on-blur: a breakpoint
   * source is only ever created by an explicit Submit. `initialNote`
   * pre-fills the field so a retry after a failed send keeps what the
   * reporter already typed.
   *
   * @implements CON-007
   * @implements CON-009
   */
  // @implements COM-2998
  // @implements COM-3004
  composeNote(
    initialNote = "",
    disclosure?: FirstRemarkDisclosure,
    options?: ComposeNoteOptions,
  ): Promise<string | null> {
    return new Promise((resolve) => {
      this.showToast("toast");

      const title = this.doc.createElement("div");
      title.className = "title";
      title.textContent = options?.heading ?? "Describe this breakpoint";
      this.toastEl.appendChild(title);

      const input = this.doc.createElement("input");
      input.type = "text";
      input.placeholder = options?.placeholder ?? "Add a one-line note (optional)";
      input.setAttribute("aria-label", "Breakpoint note");
      input.maxLength = 240;
      input.value = initialNote;
      this.toastEl.appendChild(input);

      const suggestionsEl = this.doc.createElement("div");
      suggestionsEl.className = "suggestions";
      suggestionsEl.setAttribute("data-suggestions", "matching-requests");
      suggestionsEl.hidden = true;
      this.toastEl.appendChild(suggestionsEl);

      if (disclosure) {
        this.toastEl.appendChild(this.renderDisclosureBlock(disclosure));
      }

      const actions = this.doc.createElement("div");
      actions.className = "actions";
      this.toastEl.appendChild(actions);

      let done = false;
      const finish = (value: string | null) => {
        if (done) return;
        done = true;
        if (value === null) this.hideToast();
        resolve(value);
      };

      const renderSuggestions = (matches: FeedbackRequestItem[]) => {
        suggestionsEl.innerHTML = "";
        if (!matches.length) {
          suggestionsEl.hidden = true;
          return;
        }
        suggestionsEl.hidden = false;

        const heading = this.doc.createElement("div");
        heading.className = "suggestions-heading";
        heading.textContent = "Similar existing requests";
        suggestionsEl.appendChild(heading);

        for (const item of matches) {
          const row = this.doc.createElement("div");
          row.className = "suggestion-item";
          row.setAttribute("data-suggestion-id", item.id);

          const titleSpan = this.doc.createElement("span");
          titleSpan.className = "suggestion-title";
          titleSpan.textContent = item.title;
          row.appendChild(titleSpan);

          const votesSpan = this.doc.createElement("span");
          votesSpan.className = "suggestion-votes";
          votesSpan.setAttribute("data-votes-for", item.id);
          votesSpan.textContent = `${item.likes}`;
          row.appendChild(votesSpan);

          const canVote =
            options?.onVoteSuggestion !== undefined &&
            (typeof options.voteEnabled === "function"
              ? options.voteEnabled()
              : options.voteEnabled !== false);
          if (canVote) {
            const alreadyVoted = options.votedIds?.has(item.id) ?? false;
            const voteBtn = this.doc.createElement("button");
            voteBtn.type = "button";
            voteBtn.className = "vote-btn";
            voteBtn.setAttribute("data-vote-id", item.id);
            voteBtn.textContent = alreadyVoted ? "Voted" : "Vote";
            voteBtn.disabled = alreadyVoted;
            voteBtn.addEventListener("click", async () => {
              if (voteBtn.disabled || done) return;
              voteBtn.disabled = true;
              try {
                const res = await options.onVoteSuggestion!(item);
                if (res) {
                  votesSpan.textContent = `${res.likes}`;
                  voteBtn.textContent = "Voted";
                  // Voting for an existing suggestion cancels new-request submission.
                  finish(null);
                  return;
                }
              } catch {
                // Keep form open if vote call failed transiently.
              }
              voteBtn.disabled = false;
            });
            row.appendChild(voteBtn);
          }

          suggestionsEl.appendChild(row);
        }
      };

      if (options?.onSuggest) {
        let querySeq = 0;
        const refreshSuggestions = async () => {
          const seq = ++querySeq;
          try {
            const matches = await options.onSuggest!(input.value);
            if (seq !== querySeq || done) return;
            renderSuggestions(matches);
          } catch {
            if (seq !== querySeq || done) return;
            renderSuggestions([]);
          }
        };
        input.addEventListener("input", () => {
          void refreshSuggestions();
        });
        if (initialNote.trim()) {
          void refreshSuggestions();
        }
      }

      const submit = this.doc.createElement("button");
      submit.type = "button";
      submit.className = "primary";
      submit.textContent = "Submit";
      submit.addEventListener("click", () => finish(input.value.trim()));
      actions.appendChild(submit);

      const cancel = this.doc.createElement("button");
      cancel.type = "button";
      cancel.textContent = "Cancel";
      cancel.addEventListener("click", () => finish(null));
      actions.appendChild(cancel);

      const hint = this.doc.createElement("div");
      hint.className = "hint";
      hint.textContent = "Enter to submit · Esc to cancel";
      this.toastEl.appendChild(hint);

      input.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          finish(input.value.trim());
        } else if (event.key === "Escape") {
          event.preventDefault();
          finish(null);
        }
      });

      this.doc.defaultView?.requestAnimationFrame?.(() => input.focus());
    });
  }

  /**
   * Displays the product feedback requests panel with vote counts, finished
   * elapsed time and pipeline cost (no price), off-by-default list/vote
   * controls, and an «Add your own» action below the list.
   */
  // @implements COM-3003
  // @implements COM-3004
  // @implements COM-3087
  showFeedbackPanel(options: FeedbackPanelOptions): void {
    this.showToast("toast");
    this.toastEl.setAttribute("data-panel", "feedback-requests");

    const close = this.doc.createElement("button");
    close.className = "close";
    close.type = "button";
    close.setAttribute("aria-label", "Dismiss");
    close.textContent = "✕";
    close.addEventListener("click", () => {
      this.hideToast();
      options.onClose?.();
    });
    this.toastEl.appendChild(close);

    const title = this.doc.createElement("div");
    title.className = "title";
    title.textContent = "Submit feedback";
    this.toastEl.appendChild(title);

    const showList = options.requestListEnabled === true;
    const showVote = options.voteEnabled === true && options.onVote !== undefined;
    const showBoost =
      isBoostAvailable(options.boostConfig, options.boostEnabled) &&
      options.onBoost !== undefined;

    if (showList) {
      const list = this.doc.createElement("div");
      list.className = "request-list";
      list.setAttribute("data-request-list", "true");

      const shouldSortByLikes =
        showVote || options.requests.some((req) => req.likes > 0);
      const ordered = shouldSortByLikes
        ? [...options.requests].sort(
            (a, b) => b.likes - a.likes || a.id.localeCompare(b.id),
          )
        : [...options.requests];

      for (const req of ordered) {
        const row = this.doc.createElement("div");
        row.className = "request-item";
        row.setAttribute("data-request-id", req.id);

        const meta = this.doc.createElement("div");
        meta.className = "request-meta";

        const titleEl = this.doc.createElement("span");
        titleEl.className = "request-title";
        titleEl.textContent = req.title;
        meta.appendChild(titleEl);

        const stateEl = this.doc.createElement("span");
        stateEl.className = "request-state";
        stateEl.setAttribute("data-request-state", req.state);
        stateEl.textContent = req.state;
        meta.appendChild(stateEl);

        if (req.state === "done") {
          const hasElapsed =
            typeof req.elapsed_seconds === "number" && Number.isFinite(req.elapsed_seconds);
          const hasCost =
            typeof req.pipeline_cost_usd === "number" && Number.isFinite(req.pipeline_cost_usd);
          if (hasElapsed || hasCost) {
            const metricsEl = this.doc.createElement("div");
            metricsEl.className = "request-metrics";
            metricsEl.setAttribute("data-request-metrics", req.id);
            if (hasElapsed) {
              const elapsedEl = this.doc.createElement("span");
              elapsedEl.className = "request-elapsed";
              elapsedEl.setAttribute("data-elapsed-for", req.id);
              elapsedEl.textContent = `Time: ${formatElapsedTime(req.elapsed_seconds!)}`;
              metricsEl.appendChild(elapsedEl);
            }
            if (hasCost) {
              const costEl = this.doc.createElement("span");
              costEl.className = "request-cost";
              costEl.setAttribute("data-cost-for", req.id);
              costEl.textContent = `Pipeline cost: ${formatPipelineCost(req.pipeline_cost_usd!)}`;
              metricsEl.appendChild(costEl);
            }
            meta.appendChild(metricsEl);
          }
        }

        row.appendChild(meta);

        let votesEl: HTMLSpanElement | null = null;
        if (showVote || req.likes > 0) {
          votesEl = this.doc.createElement("span");
          votesEl.className = "request-votes";
          votesEl.setAttribute("data-votes-for", req.id);
          votesEl.textContent = `${req.likes}`;
          row.appendChild(votesEl);
        }

        const appendBoostButton = () => {
          if (!showBoost) return;
          if (row.querySelector(`[data-boost-id="${req.id}"]`)) return;
          const boostBtn = this.doc.createElement("button");
          boostBtn.type = "button";
          boostBtn.className = "boost-btn";
          boostBtn.setAttribute("data-boost-id", req.id);
          boostBtn.textContent = "Boost";
          boostBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            options.onBoost!(req);
          });
          row.appendChild(boostBtn);
        };

        if (showVote) {
          const alreadyVoted = options.votedIds?.has(req.id) ?? false;
          const voteBtn = this.doc.createElement("button");
          voteBtn.type = "button";
          voteBtn.className = "vote-btn";
          voteBtn.setAttribute("data-vote-id", req.id);
          voteBtn.textContent = alreadyVoted ? "Voted" : "Like";
          voteBtn.disabled = alreadyVoted;
          if (!alreadyVoted) {
            row.classList.add("votable");
            row.title = "Click to vote (+1)";
          } else {
            row.setAttribute("data-voted", "true");
          }

          const castVote = async () => {
            if (voteBtn.disabled) return;
            voteBtn.disabled = true;
            try {
              const res = await options.onVote!(req);
              if (res) {
                if (votesEl) votesEl.textContent = `${res.likes}`;
                voteBtn.textContent = "Voted";
                row.classList.remove("votable");
                row.removeAttribute("title");
                row.setAttribute("data-voted", "true");
                appendBoostButton();
                return;
              }
            } catch {
              // Re-enable on error.
            }
            voteBtn.disabled = false;
          };

          voteBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            void castVote();
          });
          row.addEventListener("click", (e) => {
            const target = e.target as { closest?: (sel: string) => unknown } | null;
            if (target?.closest?.("button")) return;
            void castVote();
          });
          row.appendChild(voteBtn);
          if (alreadyVoted) {
            appendBoostButton();
          }
        }

        list.appendChild(row);
      }

      this.toastEl.appendChild(list);
    }

    if (options.onPickElement) {
      const pickBtn = this.doc.createElement("button");
      pickBtn.type = "button";
      pickBtn.className = "add-own-btn";
      pickBtn.setAttribute("data-action", "pick-element");
      pickBtn.textContent = "Pick element";
      pickBtn.addEventListener("click", () => options.onPickElement!());
      this.toastEl.appendChild(pickBtn);
    }

    const addOwn = this.doc.createElement("button");
    addOwn.type = "button";
    addOwn.className = "add-own-btn";
    addOwn.setAttribute("data-action", "add-your-own");
    addOwn.textContent = "Add your own";
    addOwn.addEventListener("click", () => options.onAddOwn());
    this.toastEl.appendChild(addOwn);
  }

  /**
   * Opens the Boost slider dialog and internal account view for a voted
   * request. Stays hidden when Boost is off or no owner payment channel is set.
   */
  // @implements COM-3087
  openBoostDialog(options: BoostDialogOptions): void {
    if (!isBoostAvailable(options.config)) {
      return;
    }

    const { request, config } = options;
    const currency = config.currency ?? "USD";
    const minAmount = Math.max(1, config.min_amount ?? 5);
    const maxAmount = Math.max(minAmount, config.max_amount ?? 100);
    const stepAmount = Math.max(1, config.step_amount ?? 5);
    let currentAmount = Math.min(maxAmount, Math.max(minAmount, config.default_amount ?? minAmount));
    let lastEstimate: BoostDeliveryEstimate | null = null;
    let currentAccount: BoostAccountSummary | null = options.account ?? null;

    this.showToast("toast boost-dialog");
    this.toastEl.setAttribute("data-dialog", "boost");
    this.toastEl.setAttribute("data-boost-request-id", request.id);
    this.toastEl.setAttribute("data-boost-mode", config.mode);

    const close = this.doc.createElement("button");
    close.className = "close";
    close.type = "button";
    close.setAttribute("aria-label", "Dismiss");
    close.textContent = "✕";
    close.addEventListener("click", () => {
      this.hideToast();
      options.onClose?.();
    });
    this.toastEl.appendChild(close);

    const title = this.doc.createElement("div");
    title.className = "title";
    title.textContent = "Boost request";
    this.toastEl.appendChild(title);

    const subtitle = this.doc.createElement("div");
    subtitle.className = "boost-subtitle";
    subtitle.textContent = request.title;
    this.toastEl.appendChild(subtitle);

    const channel = config.payment_channel!;
    const channelEl = this.doc.createElement("div");
    channelEl.className = "boost-channel";
    channelEl.setAttribute("data-boost-channel", channel.provider);
    channelEl.textContent = `Paid via product owner channel: ${channel.label ?? channel.provider}`;
    this.toastEl.appendChild(channelEl);

    const modeLabel = this.doc.createElement("div");
    modeLabel.className = "boost-mode-label";
    modeLabel.setAttribute("data-boost-mode-label", config.mode);
    modeLabel.textContent =
      config.mode === "estimate"
        ? "Donation toward this work · Approximate delivery time"
        : "Payment for delivery by committed date";
    this.toastEl.appendChild(modeLabel);

    const sliderSection = this.doc.createElement("div");
    sliderSection.className = "boost-slider-section";
    sliderSection.setAttribute("data-boost-slider-section", "true");

    const sliderHeader = this.doc.createElement("div");
    sliderHeader.className = "boost-slider-header";
    const sliderLabel = this.doc.createElement("span");
    sliderLabel.textContent = config.mode === "estimate" ? "Donation amount" : "Payment amount";
    const amountValueEl = this.doc.createElement("span");
    amountValueEl.className = "boost-amount-value";
    amountValueEl.setAttribute("data-boost-amount", "true");
    amountValueEl.textContent = formatBoostAmount(currentAmount, currency);
    sliderHeader.appendChild(sliderLabel);
    sliderHeader.appendChild(amountValueEl);
    sliderSection.appendChild(sliderHeader);

    const slider = this.doc.createElement("input");
    slider.type = "range";
    slider.className = "boost-slider";
    slider.min = String(minAmount);
    slider.max = String(maxAmount);
    slider.step = String(stepAmount);
    slider.value = String(currentAmount);
    slider.setAttribute("data-boost-slider", "amount");
    slider.setAttribute("aria-label", "Boost amount");
    sliderSection.appendChild(slider);

    const deliveryEl = this.doc.createElement("div");
    deliveryEl.className = "boost-delivery";
    deliveryEl.setAttribute("data-boost-delivery", "true");
    deliveryEl.textContent = "Calculating delivery time…";
    sliderSection.appendChild(deliveryEl);

    this.toastEl.appendChild(sliderSection);

    const actions = this.doc.createElement("div");
    actions.className = "actions";
    const submitBtn = this.doc.createElement("button");
    submitBtn.type = "button";
    submitBtn.className = "primary";
    submitBtn.setAttribute("data-action", "submit-boost");
    const updateSubmitLabel = () => {
      const formatted = formatBoostAmount(currentAmount, currency);
      submitBtn.textContent =
        config.mode === "estimate" ? `Donate ${formatted}` : `Pay ${formatted} for delivery`;
    };
    updateSubmitLabel();
    actions.appendChild(submitBtn);

    const cancelBtn = this.doc.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.textContent = "Close";
    cancelBtn.addEventListener("click", () => {
      this.hideToast();
      options.onClose?.();
    });
    actions.appendChild(cancelBtn);
    this.toastEl.appendChild(actions);

    const statusEl = this.doc.createElement("div");
    statusEl.className = "boost-status";
    statusEl.setAttribute("data-boost-status", "true");
    statusEl.hidden = true;
    this.toastEl.appendChild(statusEl);

    const accountContainer = this.doc.createElement("div");
    accountContainer.className = "boost-account";
    accountContainer.setAttribute("data-boost-account", "true");
    this.toastEl.appendChild(accountContainer);

    const renderEstimate = (estimate: BoostDeliveryEstimate) => {
      lastEstimate = estimate;
      deliveryEl.setAttribute("data-estimated-seconds", String(estimate.estimated_seconds));
      const timeText = formatElapsedTime(estimate.estimated_seconds);
      if (estimate.mode === "estimate") {
        deliveryEl.setAttribute("data-boost-estimate-kind", "approximate");
        deliveryEl.removeAttribute("data-boost-date-status");
        deliveryEl.textContent = `Approximate time to deliver: ${timeText} (donation)`;
        return;
      }

      const needsOwnerConfirm =
        (estimate.requires_owner_confirmation ?? config.date_confirmation === "owner_confirmed") &&
        estimate.date_confirmed !== true;
      deliveryEl.setAttribute("data-boost-estimate-kind", "committed_date");
      if (needsOwnerConfirm) {
        deliveryEl.setAttribute("data-boost-date-status", "pending_owner_confirmation");
        const dateHint = estimate.committed_date ? ` (target ${estimate.committed_date})` : "";
        deliveryEl.textContent = `Committed date: pending owner confirmation${dateHint} · ${timeText} — payment for delivery by confirmed date`;
      } else {
        deliveryEl.setAttribute(
          "data-boost-date-status",
          estimate.date_confirmed ? "confirmed" : "calculated",
        );
        const dateLabel = estimate.committed_date ?? timeText;
        deliveryEl.textContent = `Committed delivery date: ${dateLabel} (${timeText}) — payment for delivery by this date`;
      }
    };

    let estimateSeq = 0;
    const refreshEstimate = (amount: number) => {
      const seq = ++estimateSeq;
      try {
        const result = options.onEstimate(request, amount);
        if (result && typeof (result as Promise<BoostDeliveryEstimate>).then === "function") {
          void (result as Promise<BoostDeliveryEstimate>).then(
            (resolved) => {
              if (seq !== estimateSeq) return;
              renderEstimate(resolved);
            },
            () => {
              if (seq !== estimateSeq) return;
              deliveryEl.textContent = "Delivery estimate unavailable";
            },
          );
        } else {
          renderEstimate(result as BoostDeliveryEstimate);
        }
      } catch {
        deliveryEl.textContent = "Delivery estimate unavailable";
      }
    };

    const formatEntryKind = (kind: BoostAccountEntry["kind"]): string => {
      switch (kind) {
        case "boost":
          return "Boost";
        case "refund":
          return "Returned";
        case "reallocation":
          return "Reallocated";
        case "payout_request":
          return "Payout requested";
      }
    };

    const renderAccount = (account: BoostAccountSummary | null) => {
      currentAccount = account;
      accountContainer.innerHTML = "";

      const heading = this.doc.createElement("div");
      heading.className = "account-heading";
      heading.textContent = "Your internal account";
      accountContainer.appendChild(heading);

      if (!account) {
        const empty = this.doc.createElement("div");
        empty.textContent = "No internal account history yet.";
        accountContainer.appendChild(empty);
        return;
      }

      const acctCurrency = account.currency ?? currency;

      const balanceEl = this.doc.createElement("div");
      balanceEl.className = "account-balance";
      balanceEl.setAttribute("data-account-balance", String(account.available_balance));
      balanceEl.textContent = `Available balance: ${formatBoostAmount(account.available_balance, acctCurrency)}`;
      accountContainer.appendChild(balanceEl);

      const totalsEl = this.doc.createElement("div");
      totalsEl.className = "account-totals";
      totalsEl.setAttribute("data-account-totals", "true");
      totalsEl.textContent = `Boosted: ${formatBoostAmount(account.total_boosted, acctCurrency)} · Returned: ${formatBoostAmount(account.total_returned, acctCurrency)}`;
      accountContainer.appendChild(totalsEl);

      const historyEl = this.doc.createElement("div");
      historyEl.className = "account-history";
      historyEl.setAttribute("data-account-history", "true");

      if (!account.entries.length) {
        const none = this.doc.createElement("div");
        none.textContent = "No boosts or returned amounts yet.";
        historyEl.appendChild(none);
      } else {
        for (const entry of account.entries) {
          const row = this.doc.createElement("div");
          row.className = "account-entry";
          row.setAttribute("data-account-entry-id", entry.id);
          row.setAttribute("data-account-entry-kind", entry.kind);

          const desc = this.doc.createElement("span");
          const targetLabel = entry.request_title || entry.request_id || "";
          const reasonSuffix = entry.reason ? ` (${entry.reason})` : "";
          desc.textContent = targetLabel
            ? `${formatEntryKind(entry.kind)} · ${targetLabel}${reasonSuffix}`
            : `${formatEntryKind(entry.kind)}${reasonSuffix}`;
          row.appendChild(desc);

          const amt = this.doc.createElement("span");
          amt.textContent = formatBoostAmount(entry.amount, entry.currency ?? acctCurrency);
          row.appendChild(amt);

          historyEl.appendChild(row);
        }
      }
      accountContainer.appendChild(historyEl);

      const accountStatusEl = this.doc.createElement("div");
      accountStatusEl.className = "account-status";
      accountStatusEl.setAttribute("data-account-status", "true");
      accountStatusEl.hidden = true;
      accountContainer.appendChild(accountStatusEl);

      if (account.available_balance > 0) {
        const actionsWrap = this.doc.createElement("div");
        actionsWrap.className = "account-actions";

        const targets = (options.availableRequests ?? []).filter((r) => r.id !== request.id);
        if (options.onReallocate && targets.length > 0) {
          const reallocRow = this.doc.createElement("div");
          reallocRow.className = "account-reallocate-row";
          reallocRow.setAttribute("data-account-reallocate", "true");

          const select = this.doc.createElement("select");
          select.className = "account-select";
          select.setAttribute("data-reallocate-target", "true");
          select.setAttribute("aria-label", "Target request for returned balance");
          for (const target of targets) {
            const opt = this.doc.createElement("option");
            opt.value = target.id;
            opt.textContent = target.title;
            select.appendChild(opt);
          }
          reallocRow.appendChild(select);

          const reallocBtn = this.doc.createElement("button");
          reallocBtn.type = "button";
          reallocBtn.className = "account-action-btn primary";
          reallocBtn.setAttribute("data-action", "reallocate-balance");
          reallocBtn.textContent = "Apply to request";
          reallocBtn.addEventListener("click", async () => {
            if (reallocBtn.disabled || !currentAccount || currentAccount.available_balance <= 0) return;
            const targetId = select.value;
            const amountToApply = currentAccount.available_balance;
            reallocBtn.disabled = true;
            try {
              const res = await options.onReallocate!(targetId, amountToApply);
              if (res?.account) {
                renderAccount(res.account);
              } else if (options.onLoadAccount) {
                renderAccount(await options.onLoadAccount());
              } else if (res) {
                renderAccount({
                  ...currentAccount,
                  available_balance: res.available_balance,
                });
              }
              const updatedStatus = accountContainer.querySelector<HTMLElement>('[data-account-status="true"]');
              if (updatedStatus) {
                updatedStatus.hidden = false;
                updatedStatus.textContent = `Applied ${formatBoostAmount(amountToApply, acctCurrency)} to ${targetId}`;
              }
            } finally {
              reallocBtn.disabled = false;
            }
          });
          reallocRow.appendChild(reallocBtn);
          actionsWrap.appendChild(reallocRow);
        }

        if (options.onRequestPayout) {
          const payoutBtn = this.doc.createElement("button");
          payoutBtn.type = "button";
          payoutBtn.className = "account-action-btn";
          payoutBtn.setAttribute("data-action", "request-payout");
          payoutBtn.textContent = "Ask owner to pay out";
          payoutBtn.addEventListener("click", async () => {
            if (payoutBtn.disabled || !currentAccount || currentAccount.available_balance <= 0) return;
            const amountToPayout = currentAccount.available_balance;
            payoutBtn.disabled = true;
            try {
              const res = await options.onRequestPayout!(amountToPayout);
              if (res?.account) {
                renderAccount(res.account);
              } else if (options.onLoadAccount) {
                renderAccount(await options.onLoadAccount());
              } else if (res) {
                renderAccount({
                  ...currentAccount,
                  available_balance: res.available_balance,
                });
              }
              const updatedStatus = accountContainer.querySelector<HTMLElement>('[data-account-status="true"]');
              if (updatedStatus) {
                updatedStatus.hidden = false;
                updatedStatus.textContent = `Payout requested from product owner (${formatBoostAmount(amountToPayout, acctCurrency)})`;
              }
            } finally {
              payoutBtn.disabled = false;
            }
          });
          actionsWrap.appendChild(payoutBtn);
        }

        accountContainer.appendChild(actionsWrap);
      }
    };

    const onSliderChange = () => {
      const parsed = Number(slider.value);
      if (!Number.isFinite(parsed)) return;
      currentAmount = parsed;
      amountValueEl.textContent = formatBoostAmount(currentAmount, currency);
      updateSubmitLabel();
      refreshEstimate(currentAmount);
    };
    slider.addEventListener("input", onSliderChange);
    slider.addEventListener("change", onSliderChange);

    submitBtn.addEventListener("click", async () => {
      if (submitBtn.disabled || !options.onSubmitBoost) return;
      submitBtn.disabled = true;
      try {
        const res = await options.onSubmitBoost(request, currentAmount, lastEstimate);
        if (res) {
          statusEl.hidden = false;
          statusEl.textContent =
            config.mode === "estimate"
              ? `Donation of ${formatBoostAmount(res.amount, res.currency ?? currency)} recorded`
              : `Boost payment of ${formatBoostAmount(res.amount, res.currency ?? currency)} recorded`;
        }
        if (options.onLoadAccount) {
          renderAccount(await options.onLoadAccount());
        }
      } finally {
        submitBtn.disabled = false;
      }
    });

    refreshEstimate(currentAmount);
    renderAccount(currentAccount);
    if (!currentAccount && options.onLoadAccount) {
      void options.onLoadAccount().then((loaded) => {
        if (loaded) renderAccount(loaded);
      });
    }
  }

  /**
   * Displays the first-remark disclosure (destination endpoint and sent fields)
   * and blocks transmission until the user explicitly confirms or cancels.
   */
  // @implements COM-2998
  showFirstRemarkDisclosure(disclosure: FirstRemarkDisclosure): Promise<boolean> {
    return new Promise((resolve) => {
      this.showToast("toast");

      const title = this.doc.createElement("div");
      title.className = "title";
      title.textContent = "Confirm sending remark";
      this.toastEl.appendChild(title);

      this.toastEl.appendChild(this.renderDisclosureBlock(disclosure));

      const actions = this.doc.createElement("div");
      actions.className = "actions";
      this.toastEl.appendChild(actions);

      let done = false;
      const finish = (confirmed: boolean) => {
        if (done) return;
        done = true;
        this.doc.removeEventListener("keydown", onKeydown, true);
        if (!confirmed) this.hideToast();
        resolve(confirmed);
      };

      const onKeydown = (event: KeyboardEvent) => {
        if (event.key === "Escape") {
          event.preventDefault();
          finish(false);
        }
      };
      this.doc.addEventListener("keydown", onKeydown, true);

      const confirm = this.doc.createElement("button");
      confirm.type = "button";
      confirm.className = "primary";
      confirm.textContent = "Confirm & Send";
      confirm.addEventListener("click", () => finish(true));
      actions.appendChild(confirm);

      const cancel = this.doc.createElement("button");
      cancel.type = "button";
      cancel.textContent = "Cancel";
      cancel.addEventListener("click", () => finish(false));
      actions.appendChild(cancel);

      this.doc.defaultView?.requestAnimationFrame?.(() => confirm.focus());
    });
  }

  /** Resets the toast to an empty, visible panel with the given class. */
  private showToast(className: string): void {
    if (this.dismissTimer) clearTimeout(this.dismissTimer);
    this.dismissTimer = undefined;
    this.toastEl.className = className;
    this.toastEl.hidden = false;
    this.toastEl.innerHTML = "";
  }

  showSending(): void {
    this.showToast("toast");
    const title = this.doc.createElement("div");
    title.className = "title";
    title.textContent = "Sending…";
    this.toastEl.appendChild(title);
  }

  /**
   * Confirms the created `SRC-BP-*` id (and links to it when the server
   * sent a deep link), then auto-dismisses after `autoDismissMs` so the
   * affordance never leaves a panel sitting over the product UI.
   *
   * @implements CON-008
   * @implements CON-010
   */
  showSuccess(result: CaptureResult, autoDismissMs: number): void {
    this.showToast("toast");

    const close = this.doc.createElement("button");
    close.className = "close";
    close.type = "button";
    close.setAttribute("aria-label", "Dismiss");
    close.textContent = "✕";
    close.addEventListener("click", () => this.hideToast());
    this.toastEl.appendChild(close);

    const title = this.doc.createElement("div");
    title.className = "title";
    title.textContent = `Breakpoint captured · ${result.id}`;
    this.toastEl.appendChild(title);

    if (result.deep_links?.web) {
      const link = this.doc.createElement("a");
      link.href = result.deep_links.web;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = "Open in spec-editor";
      this.toastEl.appendChild(link);
    }

    if (autoDismissMs > 0) {
      this.dismissTimer = setTimeout(() => this.hideToast(), autoDismissMs);
    }
  }

  /**
   * A permanently-failed send. `onRetry` re-posts the very same frame —
   * note text included — so a 401 fixed mid-session, or a server restart,
   * costs the reporter nothing but one click.
   *
   * @implements CON-008
   * @implements CON-010
   */
  showError(message: string, onRetry?: () => void): void {
    this.showToast("toast error");
    const title = this.doc.createElement("div");
    title.className = "title";
    title.textContent = "Breakpoint capture failed";
    this.toastEl.appendChild(title);
    const detail = this.doc.createElement("div");
    detail.textContent = message;
    this.toastEl.appendChild(detail);

    if (!onRetry) return;
    const actions = this.doc.createElement("div");
    actions.className = "actions";
    const retry = this.doc.createElement("button");
    retry.type = "button";
    retry.className = "primary";
    retry.textContent = "Retry";
    retry.addEventListener("click", () => onRetry());
    actions.appendChild(retry);
    const dismiss = this.doc.createElement("button");
    dismiss.type = "button";
    dismiss.textContent = "Dismiss";
    dismiss.addEventListener("click", () => this.hideToast());
    actions.appendChild(dismiss);
    this.toastEl.appendChild(actions);
  }

  showQueued(): void {
    this.showToast("toast offline");
    const title = this.doc.createElement("div");
    title.className = "title";
    title.textContent = "Saved offline";
    this.toastEl.appendChild(title);
    const detail = this.doc.createElement("div");
    detail.textContent = "No connection — will retry automatically.";
    this.toastEl.appendChild(detail);
  }

  showPickHint(): void {
    this.showToast("toast pick-hint");
    const detail = this.doc.createElement("div");
    detail.textContent = "Click any element on the page (Esc to cancel)";
    this.toastEl.appendChild(detail);
  }

  hideToast(): void {
    if (this.dismissTimer) clearTimeout(this.dismissTimer);
    this.dismissTimer = undefined;
    this.toastEl.hidden = true;
  }

  destroy(): void {
    if (this.dismissTimer) clearTimeout(this.dismissTimer);
    this.host.remove();
  }
}
