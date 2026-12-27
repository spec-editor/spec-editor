import type { ElementLike } from "./dom-types.ts";
import { buildCssPath } from "./css-path.ts";
import { buildPayload } from "./payload.ts";
import { DEFAULT_REDACT_PATTERN } from "./redact.ts";
import { redactRouteQuery } from "./route.ts";
import { getOrCreateSessionId } from "./session.ts";
import { parseHotkey, matchesHotkey } from "./hotkey.ts";
import { enqueue, flushQueue, type QueuedRequest, DEFAULT_QUEUE_CAP } from "./queue.ts";
import {
  buildHeaders,
  buildOwnerCheckoutUrl,
  computeSignature,
  fetchBoostAccount,
  fetchBoostConfig,
  fetchBoostEstimate,
  fetchFeedbackRequests,
  fetchStatus,
  hooksUrl,
  postBoostPayoutRequest,
  postBoostReallocate,
  postBoostSubmit,
  postFeedbackVote,
  postJson,
  type SendOutcome,
} from "./transport.ts";
import { isBoostAvailable, SdkUi, type ComposeNoteOptions, type FirstRemarkDisclosure } from "./ui.ts";
import { closestSpecElement, resolveElementSpecId } from "./spec-id.ts";
import type { HotkeyDescriptor } from "./hotkey.ts";
import type {
  BoostAccountSummary,
  BoostConfig,
  BoostDeliveryEstimate,
  BoostPaymentHandoff,
  BoostPayoutRequestResult,
  BoostReallocateResult,
  BoostSubmitResult,
  BreakpointStatus,
  CaptureResult,
  FeedbackRequestItem,
  FeedbackRequestsResponse,
  FeedbackVoteResult,
  ScreenshotHookResult,
  SpecEditorSdk,
  SpecEditorSdkConfig,
  StateData,
} from "./types.ts";

export const DEFAULT_HOTKEY = "Alt+Shift+B";
export const DEFAULT_SUCCESS_TOAST_MS = 5000;
export const DISCLOSURE_STORAGE_KEY = "specEditor.breakpoints.disclosureAcknowledged";

interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
}

function safeStorage(get: () => Storage): StorageLike {
  return {
    getItem(key: string): string | null {
      try {
        return get().getItem(key);
      } catch {
        return null;
      }
    },
    setItem(key: string, value: string): void {
      try {
        get().setItem(key, value);
      } catch {
        // quota exceeded / unavailable — degrade silently
      }
    },
  };
}

function blobToDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}

async function resolveScreenshot(result: ScreenshotHookResult): Promise<string | undefined> {
  if (!result) return undefined;
  if (typeof result === "string") return result;
  if (typeof Blob !== "undefined" && result instanceof Blob) {
    try {
      return await blobToDataUrl(result);
    } catch {
      return undefined;
    }
  }
  return undefined;
}

const SUGGESTION_STOP_WORDS = new Set([
  "a", "an", "and", "as", "at", "be", "by", "for", "from", "in",
  "is", "it", "my", "of", "on", "or", "the", "to", "we", "with",
]);

function normalizeText(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim();
}

function tokenizeText(normalized: string): string[] {
  if (!normalized) return [];
  const seen = new Set<string>();
  const tokens: string[] = [];
  for (const part of normalized.split(/\s+/)) {
    if (part.length < 2 || SUGGESTION_STOP_WORDS.has(part)) continue;
    if (!seen.has(part)) {
      seen.add(part);
      tokens.push(part);
    }
  }
  return tokens;
}

/**
 * Filters and ranks existing product requests that match the user's typed text.
 */
// @implements COM-3004
export function matchFeedbackRequests(
  query: string,
  requests: readonly FeedbackRequestItem[],
  app?: string,
): FeedbackRequestItem[] {
  const queryNorm = normalizeText(query);
  if (!queryNorm) return [];
  const queryTokens = tokenizeText(queryNorm);
  const appFilter = app?.trim();

  const scored: Array<{ item: FeedbackRequestItem; score: number }> = [];
  for (const item of requests) {
    if (appFilter && item.app && item.app !== appFilter) continue;
    const titleNorm = normalizeText(item.title);
    if (!titleNorm) continue;

    let score = 0;
    if (queryNorm.length >= 3 && (titleNorm.includes(queryNorm) || queryNorm.includes(titleNorm))) {
      score += 10;
    }

    if (queryTokens.length > 0) {
      const titleTokens = tokenizeText(titleNorm);
      for (const qToken of queryTokens) {
        if (titleTokens.includes(qToken)) {
          score += 3;
        } else if (
          qToken.length >= 3 &&
          titleTokens.some((t) => t.length >= 3 && (t.startsWith(qToken) || qToken.startsWith(t)))
        ) {
          score += 2;
        }
      }
    }

    if (score > 0) {
      scored.push({ item, score });
    }
  }

  scored.sort((a, b) => {
    if (b.score !== a.score) return b.score - a.score;
    if (b.item.likes !== a.item.likes) return b.item.likes - a.item.likes;
    return a.item.id.localeCompare(b.item.id);
  });
  return scored.map((entry) => entry.item);
}

export class SpecEditorSdkImpl implements SpecEditorSdk {
  readonly sessionId: string;
  private readonly config: SpecEditorSdkConfig;
  private readonly ui: SdkUi;
  private readonly localQueueStorage: StorageLike;
  private localCaptureSeq = 0;
  private selecting = false;
  private pickHintVisible = false;
  private panelOpen = false;
  private destroyed = false;
  private disclosureAcknowledged = false;
  private cachedRequests: FeedbackRequestItem[] | null = null;
  private cachedVoteEnabled = false;
  private cachedBoostConfig: BoostConfig | null = null;
  private readonly votedRequests = new Map<string, number>();
  private readonly hotkeyDescriptor: HotkeyDescriptor;
  private readonly doc: Document;
  private readonly win: Window;

  private readonly onKeydown = (event: KeyboardEvent): void => {
    if (matchesHotkey(event, this.hotkeyDescriptor)) {
      event.preventDefault();
      this.toggle();
      return;
    }
    if (this.selecting && event.key === "Escape") {
      this.stop();
    }
  };

  private readonly onMouseMove = (event: MouseEvent): void => {
    if (!this.selecting) return;
    const path = typeof event.composedPath === "function" ? event.composedPath() : [];
    if (path.includes(this.ui.host)) {
      this.ui.showOutline(null);
      return;
    }
    const target = event.target as Element | null;
    if (!target || typeof target.getBoundingClientRect !== "function") return;
    // Highlight the nearest `data-spec-id` ancestor (and name it), not the
    // raw node under the cursor — that is the element a capture here binds
    // to. Unannotated regions still outline, just without a badge.
    const annotated = closestSpecElement(target as unknown as ElementLike);
    const outlined = (annotated?.element ?? (target as unknown as ElementLike)) as unknown as Element;
    if (typeof outlined.getBoundingClientRect !== "function") return;
    this.ui.showOutline(outlined.getBoundingClientRect(), annotated?.specId ?? null);
  };

  private readonly onClick = (event: MouseEvent): void => {
    if (!this.selecting) return;
    const path = typeof event.composedPath === "function" ? event.composedPath() : [];
    if (path.includes(this.ui.host)) return; // let clicks on our own UI behave normally

    event.preventDefault();
    event.stopImmediatePropagation();
    const target = event.target as Element | null;
    this.stopSelecting();
    if (target) {
      void this.performCapture(target);
    }
  };

  constructor(config: SpecEditorSdkConfig, doc: Document, win: Window) {
    this.config = config;
    this.doc = doc;
    this.win = win;
    this.hotkeyDescriptor = parseHotkey(config.hotkey ?? DEFAULT_HOTKEY);
    this.localQueueStorage = safeStorage(() => win.localStorage);
    this.sessionId = getOrCreateSessionId(safeStorage(() => win.sessionStorage));
    this.ui = new SdkUi(doc, {
      showButton: config.button !== false,
      onButtonToggle: () => {
        if (this.config.buttonAction === "pick") {
          this.toggle();
          return;
        }
        if (this.panelOpen) {
          this.panelOpen = false;
          this.ui.hideToast();
          this.ui.setButtonPressed(false);
          return;
        }
        void this.openFeedbackPanel();
      },
    });

    doc.addEventListener("keydown", this.onKeydown, true);
    doc.addEventListener("mousemove", this.onMouseMove, true);
    doc.addEventListener("click", this.onClick, true);
    win.addEventListener("online", this.flush);

    void this.flush();
  }

  private toggle(): void {
    this.start();
  }

  /** @implements WID-031 — starts capture mode; a second call exits it (no frame, no source). */
  start(): void {
    if (this.destroyed) return;
    if (this.selecting) {
      this.stopSelecting();
      return;
    }
    this.selecting = true;
    this.ui.setButtonPressed(true);
    this.ui.showPickHint();
    this.pickHintVisible = true;
  }

  stop(): void {
    this.stopSelecting();
  }

  private stopSelecting(): void {
    this.selecting = false;
    this.ui.setButtonPressed(false);
    this.ui.showOutline(null);
    if (this.pickHintVisible) {
      this.pickHintVisible = false;
      this.ui.hideToast();
    }
  }

  async capture(el: Element, note?: string): Promise<CaptureResult | void> {
    return this.performCapture(el, note);
  }

  // @implements COM-3201
  private isLocalMode(): boolean {
    return this.config.captureMode === "local";
  }

  // @implements COM-3201
  private captureEndpointLabel(): string {
    if (this.isLocalMode()) return "local";
    return hooksUrl(this.config.endpoint ?? "");
  }

  // @implements COM-2998
  private isDisclosureAcknowledged(): boolean {
    if (this.disclosureAcknowledged) return true;
    const stored = this.localQueueStorage.getItem(DISCLOSURE_STORAGE_KEY);
    if (stored === this.captureEndpointLabel()) {
      this.disclosureAcknowledged = true;
      return true;
    }
    return false;
  }

  // @implements COM-2998
  private markDisclosureAcknowledged(): void {
    this.disclosureAcknowledged = true;
    this.localQueueStorage.setItem(DISCLOSURE_STORAGE_KEY, this.captureEndpointLabel());
  }

  // @implements COM-2998
  private buildDisclosure(el: Element, remark?: string): FirstRemarkDisclosure {
    const elementLike = el as unknown as ElementLike;
    const specId = resolveElementSpecId(
      elementLike,
      this.config.specId as ((el: ElementLike) => string | null) | undefined,
    );
    const cssPath = buildCssPath(elementLike);
    const elementLabel = specId ? `${specId} (${cssPath})` : cssPath;
    const rawRoute = this.win.location.pathname + this.win.location.search;
    const route = redactRouteQuery(rawRoute, this.config.redact ?? DEFAULT_REDACT_PATTERN);
    return {
      endpoint: this.captureEndpointLabel(),
      product: this.config.app,
      route,
      title: this.doc.title,
      element: elementLabel,
      remark,
    };
  }

  // @implements COM-3004
  private isAuthenticated(): boolean {
    return Boolean(this.config.allowAnonymous || this.config.userId?.trim() || this.config.reporter?.trim());
  }

  // @implements COM-3004
  private resolveUserId(): string {
    return this.config.userId?.trim() || this.config.reporter?.trim() || this.sessionId;
  }

  // @implements COM-3004
  private votedIdsForCurrentUser(): Set<string> {
    const prefix = `${this.resolveUserId()}:`;
    const ids = new Set<string>();
    for (const key of this.votedRequests.keys()) {
      if (key.startsWith(prefix)) {
        ids.add(key.slice(prefix.length));
      }
    }
    return ids;
  }

  // @implements COM-3004
  async listRequests(): Promise<FeedbackRequestsResponse> {
    if (this.isLocalMode()) {
      const requests = this.config.onListLocalRequests
        ? await this.config.onListLocalRequests()
        : [];
      this.cachedRequests = requests.map((item) => ({ ...item }));
      this.cachedVoteEnabled = false;
      return { requests, vote_enabled: false };
    }
    if (!this.config.endpoint) {
      this.cachedRequests = [];
      this.cachedVoteEnabled = false;
      return { requests: [], vote_enabled: false };
    }
    const res = await fetchFeedbackRequests(this.config.endpoint, this.config.token ?? "", this.config.app);
    this.cachedRequests = res.requests.map((item) => ({ ...item }));
    this.cachedVoteEnabled =
      Boolean(res.vote_enabled) && this.config.voteEnabled !== false && this.isAuthenticated();
    return res;
  }

  // @implements COM-3004
  async voteRequest(requestId: string): Promise<FeedbackVoteResult> {
    if (!this.isAuthenticated()) {
      return {
        id: requestId,
        likes: 0,
        voted: false,
        already_voted: false,
      };
    }
    const userId = this.resolveUserId();
    const voteKey = `${userId}:${requestId}`;
    const existingLikes = this.votedRequests.get(voteKey);
    if (existingLikes !== undefined) {
      return {
        id: requestId,
        likes: existingLikes,
        voted: false,
        already_voted: true,
      };
    }

    const result = await postFeedbackVote(
      this.config.endpoint ?? "",
      this.config.token ?? "",
      requestId,
      userId,
      this.config.secret,
    );
    this.votedRequests.set(voteKey, result.likes);
    if (this.cachedRequests) {
      for (const req of this.cachedRequests) {
        if (req.id === requestId) {
          req.likes = result.likes;
        }
      }
    }
    return result;
  }

  // @implements COM-3004
  async suggestMatchingRequests(query: string): Promise<FeedbackRequestItem[]> {
    if (!query.trim()) return [];
    if (this.cachedRequests === null) {
      try {
        await this.listRequests();
      } catch {
        this.cachedRequests = [];
        this.cachedVoteEnabled = false;
        return [];
      }
    }
    return matchFeedbackRequests(query, this.cachedRequests ?? [], this.config.app);
  }

  // @implements COM-3088
  async getBoostConfig(forceRefresh = false): Promise<BoostConfig> {
    if (this.config.boostEnabled === false) {
      return { enabled: false, mode: "estimate", payment_channel: null };
    }
    if (!forceRefresh && this.cachedBoostConfig) {
      return this.cachedBoostConfig;
    }
    if (!forceRefresh && this.config.boostConfig) {
      this.cachedBoostConfig = { ...this.config.boostConfig };
      return this.cachedBoostConfig;
    }
    const fetched = await fetchBoostConfig(this.config.endpoint ?? "", this.config.token ?? "");
    this.cachedBoostConfig = fetched;
    return fetched;
  }

  // @implements COM-3088
  async estimateBoost(requestId: string, amount: number): Promise<BoostDeliveryEstimate> {
    let mode = this.cachedBoostConfig?.mode ?? this.config.boostConfig?.mode;
    if (!mode) {
      try {
        const cfg = await this.getBoostConfig();
        mode = cfg.mode;
      } catch {
        mode = undefined;
      }
    }
    return fetchBoostEstimate(this.config.endpoint ?? "", this.config.token ?? "", requestId, amount, mode);
  }

  // @implements COM-3088
  async boostRequest(
    requestId: string,
    amount: number,
    estimate?: BoostDeliveryEstimate | null,
  ): Promise<BoostSubmitResult | null> {
    const config = await this.getBoostConfig();
    if (!isBoostAvailable(config, this.config.boostEnabled)) {
      throw new Error("Boost is disabled or no owner payment channel is configured");
    }
    if (!Number.isFinite(amount) || amount <= 0) {
      throw new Error("Boost amount must be positive");
    }

    const channel = config.payment_channel!;
    const userId = this.resolveUserId();
    const currency = config.currency ?? "USD";
    const resolvedEstimate =
      estimate ?? (await this.estimateBoost(requestId, amount));

    const defaultCheckoutUrl = buildOwnerCheckoutUrl(channel, {
      requestId,
      userId,
      amount,
      currency,
    });
    const handoff: BoostPaymentHandoff = {
      request_id: requestId,
      user_id: userId,
      amount,
      currency,
      mode: config.mode,
      channel,
      checkout_url: defaultCheckoutUrl,
    };

    let paymentReference: string | undefined;
    let checkoutUrl: string | null = defaultCheckoutUrl;

    if (this.config.onBoostPayment) {
      const confirmation = await this.config.onBoostPayment(handoff);
      if (confirmation && confirmation.paid === false) {
        return null;
      }
      if (confirmation?.payment_reference) {
        paymentReference = confirmation.payment_reference;
      }
      if (confirmation && confirmation.checkout_url !== undefined) {
        checkoutUrl = confirmation.checkout_url;
      }
    } else if (checkoutUrl && typeof this.win.open === "function") {
      this.win.open(checkoutUrl, "_blank", "noopener,noreferrer");
    }

    const result = await postBoostSubmit(
      this.config.endpoint ?? "",
      this.config.token ?? "",
      {
        requestId,
        userId,
        amount,
        currency,
        mode: config.mode,
        committedDate: resolvedEstimate?.committed_date ?? null,
        channel,
        paymentReference,
        checkoutUrl,
      },
      this.config.secret,
    );

    if (this.cachedRequests) {
      for (const req of this.cachedRequests) {
        if (req.id === requestId) {
          req.boost_total_usd = Number(((req.boost_total_usd ?? 0) + result.amount).toFixed(2));
        }
      }
    }

    return result;
  }

  // @implements COM-3088
  async fetchBoostAccount(): Promise<BoostAccountSummary> {
    return fetchBoostAccount(this.config.endpoint ?? "", this.config.token ?? "", this.resolveUserId());
  }

  // @implements COM-3088
  async reallocateBoostBalance(
    targetRequestId: string,
    amount: number,
  ): Promise<BoostReallocateResult> {
    const result = await postBoostReallocate(
      this.config.endpoint ?? "",
      this.config.token ?? "",
      this.resolveUserId(),
      targetRequestId,
      amount,
      this.config.secret,
    );
    if (this.cachedRequests) {
      for (const req of this.cachedRequests) {
        if (req.id === targetRequestId) {
          req.boost_total_usd = Number(((req.boost_total_usd ?? 0) + result.amount).toFixed(2));
        }
      }
    }
    return result;
  }

  // @implements COM-3088
  async requestBoostPayout(amount: number, note?: string): Promise<BoostPayoutRequestResult> {
    return postBoostPayoutRequest(
      this.config.endpoint ?? "",
      this.config.token ?? "",
      this.resolveUserId(),
      amount,
      note,
      this.config.secret,
    );
  }

  // @implements COM-3088
  private async openBoostDialog(request: FeedbackRequestItem): Promise<void> {
    if (this.destroyed) return;
    let boostConfig: BoostConfig;
    try {
      boostConfig = await this.getBoostConfig();
    } catch {
      return;
    }
    if (this.destroyed || !isBoostAvailable(boostConfig, this.config.boostEnabled)) return;

    this.panelOpen = true;
    this.ui.setButtonPressed(true);
    this.ui.openBoostDialog({
      request,
      config: boostConfig,
      availableRequests: this.cachedRequests ?? [],
      onEstimate: (req, amount) => this.estimateBoost(req.id, amount),
      onSubmitBoost: (req, amount, estimate) => this.boostRequest(req.id, amount, estimate),
      onReallocate: (targetId, amount) => this.reallocateBoostBalance(targetId, amount),
      onRequestPayout: (amount) => this.requestBoostPayout(amount),
      onLoadAccount: () => this.fetchBoostAccount(),
      onClose: () => {
        this.panelOpen = false;
        this.ui.setButtonPressed(false);
      },
    });
  }

  // @implements COM-3003
  // @implements COM-3004
  // @implements COM-3088
  async openFeedbackPanel(): Promise<void> {
    if (this.destroyed) return;
    let requests: FeedbackRequestItem[] = [];
    let requestListEnabled = false;
    let voteEnabled = false;
    let boostConfig: BoostConfig | null = null;

    if (this.config.requestListEnabled !== false) {
      try {
        const res = await this.listRequests();
        if (this.destroyed) return;
        requests = res.requests;
        requestListEnabled = true;
        voteEnabled =
          Boolean(res.vote_enabled) && this.config.voteEnabled !== false && this.isAuthenticated();
      } catch {
        if (this.destroyed) return;
        requests = [];
        requestListEnabled = false;
        voteEnabled = false;
      }
    }

    if (this.config.boostEnabled !== false) {
      try {
        boostConfig = await this.getBoostConfig();
        if (this.destroyed) return;
      } catch {
        if (this.destroyed) return;
        boostConfig = null;
      }
    }

    this.panelOpen = true;
    this.ui.setButtonPressed(true);
    this.ui.showFeedbackPanel({
      requests,
      requestListEnabled,
      voteEnabled,
      votedIds: this.votedIdsForCurrentUser(),
      onVote: (req) => this.voteRequest(req.id),
      boostConfig,
      boostEnabled: this.config.boostEnabled,
      onBoost: (req) => {
        void this.openBoostDialog(req);
      },
      onPickElement:
        this.config.addOwnAction === "pick"
          ? undefined
          : () => {
              this.panelOpen = false;
              this.ui.hideToast();
              this.start();
            },
      onAddOwn: () => {
        if (this.config.addOwnAction === "pick") {
          this.panelOpen = false;
          this.ui.hideToast();
          this.start();
          return;
        }
        this.panelOpen = false;
        this.ui.setButtonPressed(false);
        const target = this.doc.body ?? this.doc.documentElement;
        void this.performCapture(target, undefined, {
          heading: "Add your own request",
          placeholder: "Describe your request",
        });
      },
      onClose: () => {
        this.panelOpen = false;
        this.ui.setButtonPressed(false);
      },
    });
  }

  /** @implements COM-030 */
  // @implements COM-2998
  // @implements COM-3004
  private async performCapture(
    el: Element,
    explicitNote?: string,
    composeOverrides?: Pick<ComposeNoteOptions, "heading" | "placeholder">,
  ): Promise<CaptureResult | void> {
    if (this.destroyed) return;

    let state: StateData | undefined;
    try {
      state = await this.config.state?.();
    } catch {
      state = undefined;
    }

    let screenshot: string | undefined;
    try {
      const raw = await this.config.screenshot?.();
      screenshot = await resolveScreenshot(raw);
    } catch {
      screenshot = undefined;
    }

    const needsDisclosure = !this.isDisclosureAcknowledged();

    let note = explicitNote;
    if (note === undefined) {
      if (this.config.note !== false) {
        const disclosure = needsDisclosure ? this.buildDisclosure(el) : undefined;
        const composed = await this.ui.composeNote("", disclosure, {
          heading: composeOverrides?.heading,
          placeholder: composeOverrides?.placeholder,
          onSuggest: (query) => this.suggestMatchingRequests(query),
          onVoteSuggestion: (req) => this.voteRequest(req.id),
          voteEnabled: () => this.cachedVoteEnabled,
          votedIds: this.votedIdsForCurrentUser(),
        });
        if (composed === null) return; // Cancel or voted for existing suggestion — nothing is ever posted
        if (needsDisclosure) this.markDisclosureAcknowledged();
        note = composed;
      } else {
        note = "";
        if (needsDisclosure) {
          const confirmed = await this.ui.showFirstRemarkDisclosure(this.buildDisclosure(el));
          if (!confirmed) return; // Cancel — nothing is ever posted
          this.markDisclosureAcknowledged();
        }
      }
    } else if (needsDisclosure) {
      const confirmed = await this.ui.showFirstRemarkDisclosure(this.buildDisclosure(el, note));
      if (!confirmed) return; // Cancel — nothing is ever posted
      this.markDisclosureAcknowledged();
    }

    const payload = buildPayload({
      app: this.config.app,
      version: this.config.version,
      commit: this.config.commit,
      environment: this.config.environment,
      reporter: this.config.reporter,
      sessionId: this.sessionId,
      route: this.win.location.pathname + this.win.location.search,
      title: this.doc.title,
      element: el as unknown as ElementLike,
      specIdFn: this.config.specId as ((el: ElementLike) => string | null) | undefined,
      state,
      screenshot,
      note,
      redactPattern: this.config.redact,
    });

    // @implements COM-3201
    if (this.isLocalMode()) {
      const customResult = await this.config.onLocalCapture?.(payload);
      const result: CaptureResult = customResult ?? {
        id: `local-${Date.now()}-${++this.localCaptureSeq}`,
        deep_links: {},
      };
      this.ui.showSuccess(result, this.config.successToastMs ?? DEFAULT_SUCCESS_TOAST_MS);
      this.config.onCaptured?.(result);
      return result;
    }

    return this.send(JSON.stringify(payload));
  }

  /** Posts one already-built frame — the retry path re-sends this exact
   * body, so the note the reporter typed survives a failed attempt.
   * @implements COM-031 */
  // @implements COM-2999
  // @implements COM-3201
  private async send(body: string): Promise<CaptureResult | void> {
    this.ui.showSending();

    const signature = await computeSignature(this.config.secret, body);
    const headers = buildHeaders(this.config.token, signature);
    const url = hooksUrl(this.config.endpoint ?? "");

    const outcome = await postJson(url, headers, body);
    return this.handleOutcome(outcome, body);
  }

  private handleOutcome(outcome: SendOutcome, body: string): CaptureResult | void {
    if (outcome.ok && outcome.result) {
      this.ui.showSuccess(outcome.result, this.config.successToastMs ?? DEFAULT_SUCCESS_TOAST_MS);
      this.config.onCaptured?.(outcome.result);
      return outcome.result;
    }

    const transient = outcome.networkError || (outcome.status !== undefined && outcome.status >= 500);
    if (transient) {
      const request: QueuedRequest = { body, queuedAt: new Date().toISOString() };
      enqueue(this.localQueueStorage, request, this.config.queueCap ?? DEFAULT_QUEUE_CAP);
      this.ui.showQueued();
      return;
    }

    this.ui.showError(outcome.error ?? "Request failed", () => {
      void this.send(body);
    });
  }

  /**
   * Retries queued captures against the CURRENT config (endpoint/token/secret
   * as of this `init()`), not whatever was configured when they were queued
   * — the common case is "the product's owner token still works, the
   * network was briefly down", but this also lets a corrected `endpoint`
   * take effect on the next page load.
   */
  private readonly flush = async (): Promise<void> => {
    if (this.destroyed || this.isLocalMode() || !this.config.endpoint) return;
    const url = hooksUrl(this.config.endpoint);
    await flushQueue(this.localQueueStorage, async (item) => {
      const signature = await computeSignature(this.config.secret, item.body);
      const headers = buildHeaders(this.config.token, signature);
      const outcome = await postJson(url, headers, item.body);
      if (outcome.ok && outcome.result) {
        this.config.onCaptured?.(outcome.result);
        return true;
      }
      if (!outcome.networkError && outcome.status !== undefined && outcome.status < 500) {
        return true; // permanently invalid — drop rather than retry forever
      }
      return false;
    });
  };

  async status(id: string): Promise<BreakpointStatus> {
    return fetchStatus(this.config.endpoint ?? "", this.config.token ?? "", id);
  }

  destroy(): void {
    if (this.destroyed) return;
    this.destroyed = true;
    this.panelOpen = false;
    this.stopSelecting();
    this.doc.removeEventListener("keydown", this.onKeydown, true);
    this.doc.removeEventListener("mousemove", this.onMouseMove, true);
    this.doc.removeEventListener("click", this.onClick, true);
    this.win.removeEventListener("online", this.flush);
    this.ui.destroy();
  }
}

/**
 * The most recent browser-side instance returned by {@link init}. Repeated
 * `init()` calls are a single idempotent mount: each one destroys the prior
 * active instance (removing its listeners and host element) before mounting
 * the new one, so the hosted web UI always carries exactly one shadow-DOM
 * widget host and one Submit feedback popup.
 *
 * @implements COM-3003
 */
let activeBrowserSdk: SpecEditorSdkImpl | null = null;

/**
 * Initializes the SDK. Safe to call in non-browser environments (SSR): it
 * degrades to a set of no-op methods rather than throwing, since `document`
 * and friends are unavailable there.
 */
// @implements COM-3201
// @implements COM-3003
export function init(config: SpecEditorSdkConfig): SpecEditorSdk {
  const isLocal = config?.captureMode === "local";
  if (!config || !config.app || (!isLocal && !config.endpoint)) {
    throw new Error(
      "SpecEditorSDK.init: `app` is required, and `endpoint` is required unless `captureMode` is \"local\"",
    );
  }

  if (typeof document === "undefined" || typeof window === "undefined") {
    return {
      start() {},
      stop() {},
      async capture() {},
      async status() {
        throw new Error("SpecEditorSDK: unavailable outside a browser");
      },
      async listRequests() {
        return { requests: [], vote_enabled: false };
      },
      async voteRequest() {
        throw new Error("SpecEditorSDK: unavailable outside a browser");
      },
      async suggestMatchingRequests() {
        return [];
      },
      async openFeedbackPanel() {},
      async getBoostConfig() {
        return { enabled: false, mode: "estimate", payment_channel: null };
      },
      async estimateBoost() {
        throw new Error("SpecEditorSDK: unavailable outside a browser");
      },
      async boostRequest() {
        throw new Error("SpecEditorSDK: unavailable outside a browser");
      },
      async fetchBoostAccount() {
        throw new Error("SpecEditorSDK: unavailable outside a browser");
      },
      async reallocateBoostBalance() {
        throw new Error("SpecEditorSDK: unavailable outside a browser");
      },
      async requestBoostPayout() {
        throw new Error("SpecEditorSDK: unavailable outside a browser");
      },
      destroy() {},
      sessionId: "",
    };
  }

  // @implements COM-3003 — idempotent mount: retire the prior active
  // instance (its keydown/mousemove/click listeners and its host element)
  // before mounting the replacement.
  if (activeBrowserSdk) {
    activeBrowserSdk.destroy();
  }
  const sdk = new SpecEditorSdkImpl(config, document, window);
  activeBrowserSdk = sdk;
  return sdk;
}
