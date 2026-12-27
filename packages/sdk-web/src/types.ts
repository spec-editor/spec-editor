import type { ElementLike } from "./dom-types.ts";

export interface StateEntity {
  type: string;
  id: string;
}

export interface StateData {
  entities?: StateEntity[];
  filters?: Record<string, unknown>;
  form?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface ScreenInfo {
  route?: string;
  title?: string;
  spec_id?: string | null;
}

export interface BoundsInfo {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface ElementInfo {
  spec_id?: string | null;
  path: string;
  role?: string;
  text?: string;
  bounds?: BoundsInfo;
}

/** `POST {endpoint}/hooks/breakpoint` body — `spec-editor/breakpoint-capture/v1`. */
export interface BreakpointPayload {
  schema: "spec-editor/breakpoint-capture/v1";
  app: string;
  version?: string;
  commit?: string;
  environment?: string;
  reporter?: string;
  session_id: string;
  captured_at: string;
  screen: ScreenInfo;
  element: ElementInfo;
  state?: StateData;
  screenshot?: string;
  note?: string;
}

export interface DeepLinks {
  web?: string;
  vscode?: string;
  [key: string]: string | undefined;
}

export interface CaptureResult {
  id: string;
  occurrences?: number;
  deep_links: DeepLinks;
  status_url?: string;
}

export interface BreakpointStatus {
  id: string;
  dialogue_status?: string;
  occurrences?: number;
  change_ids?: string[];
  closed?: boolean;
  deep_links?: DeepLinks;
}

export interface ApiError {
  error: string;
}

// @implements COM-3003
// @implements COM-3004
export type FeedbackRequestState = "asked" | "in work" | "done";

// @implements COM-3003
// @implements COM-3004
// @implements COM-3087
export interface FeedbackRequestItem {
  id: string;
  title: string;
  state: FeedbackRequestState;
  likes: number;
  app?: string;
  elapsed_seconds?: number | null;
  pipeline_cost_usd?: number | null;
  boost_total_usd?: number;
}

// @implements COM-3004
export interface FeedbackRequestsResponse {
  requests: FeedbackRequestItem[];
  vote_enabled: boolean;
}

// @implements COM-3004
export interface FeedbackVoteResult {
  id: string;
  likes: number;
  voted: boolean;
  already_voted: boolean;
}

// @implements COM-3087
export type BoostTimeMode = "estimate" | "committed_date";

// @implements COM-3087
export type BoostDateConfirmationPolicy = "calculated" | "owner_confirmed";

// @implements COM-3087
export interface BoostPaymentChannel {
  provider: string;
  label?: string;
  checkout_url?: string;
  account_id?: string;
}

// @implements COM-3087
export interface BoostConfig {
  enabled: boolean;
  mode: BoostTimeMode;
  date_confirmation?: BoostDateConfirmationPolicy;
  payment_channel?: BoostPaymentChannel | null;
  currency?: string;
  min_amount?: number;
  max_amount?: number;
  step_amount?: number;
  default_amount?: number;
}

// @implements COM-3087
export interface BoostDeliveryEstimate {
  request_id: string;
  amount: number;
  currency?: string;
  mode: BoostTimeMode;
  estimated_seconds: number;
  committed_date?: string | null;
  date_confirmed?: boolean;
  requires_owner_confirmation?: boolean;
  payment_kind?: "donation" | "payment";
}

// @implements COM-3087
export type BoostAccountEntryKind = "boost" | "refund" | "reallocation" | "payout_request";

// @implements COM-3087
export interface BoostAccountEntry {
  id: string;
  kind: BoostAccountEntryKind;
  amount: number;
  currency?: string;
  request_id?: string | null;
  request_title?: string | null;
  created_at: string;
  reason?: string | null;
  status?: string | null;
}

// @implements COM-3087
export interface BoostAccountSummary {
  user_id: string;
  currency?: string;
  available_balance: number;
  total_boosted: number;
  total_returned: number;
  entries: BoostAccountEntry[];
}

// @implements COM-3087
export interface BoostSubmitResult {
  boost_id: string;
  request_id: string;
  amount: number;
  currency?: string;
  mode: BoostTimeMode;
  committed_date?: string | null;
  date_confirmed?: boolean;
  checkout_url?: string | null;
}

// @implements COM-3087
export interface BoostReallocateResult {
  target_request_id: string;
  amount: number;
  available_balance: number;
  account?: BoostAccountSummary;
}

// @implements COM-3087
export interface BoostPayoutRequestResult {
  payout_id: string;
  amount: number;
  status: string;
  available_balance: number;
  account?: BoostAccountSummary;
}

// @implements COM-3088
export interface BoostPaymentHandoff {
  request_id: string;
  user_id: string;
  amount: number;
  currency: string;
  mode: BoostTimeMode;
  channel: BoostPaymentChannel;
  checkout_url?: string | null;
}

// @implements COM-3088
export interface BoostPaymentConfirmation {
  /** Payment reference or receipt id returned by the owner's payment channel. */
  payment_reference?: string;
  /** Optional checkout URL returned or opened by the owner's payment channel. */
  checkout_url?: string | null;
  /** Set to false if the user cancelled or the owner's payment channel declined payment. */
  paid?: boolean;
}

export type ScreenshotHookResult = string | Blob | null | undefined;

// @implements COM-3201
export type CaptureMode = "webhook" | "local";

export interface SpecEditorSdkConfig {
  /** Capture transport mode: "webhook" (default when endpoint is set) or "local" (in-browser OSS capture). */
  // @implements COM-3201
  captureMode?: CaptureMode;
  endpoint?: string;
  token?: string;
  secret?: string;
  app: string;
  /** Optional handler invoked with the captured payload in "local" capture mode. */
  // @implements COM-3201
  onLocalCapture?: (
    payload: BreakpointPayload,
  ) => Promise<CaptureResult | void> | CaptureResult | void;
  /** Optional handler returning existing submitted items to show in the feedback panel in "local" mode. */
  onListLocalRequests?: () => Promise<FeedbackRequestItem[]>;
  /** Behavior of the "Add your own" button inside the feedback panel: `"note"` opens the note composer directly (default), `"pick"` enters DOM element pointing mode. */
  addOwnAction?: "note" | "pick";
  version?: string;
  commit?: string;
  environment?: string;
  reporter?: string;
  /** Stable identifier of the current product user for one-vote-per-user voting. */
  // @implements COM-3003
  // @implements COM-3004
  userId?: string;
  /** Allow anonymous visitors (using sessionId) to vote and boost in addition to logged-in users. */
  allowAnonymous?: boolean;
  /** Whether the product owner enabled the feedback request list in the panel (off by default). */
  // @implements COM-3003
  requestListEnabled?: boolean;
  /** Whether the product owner enabled Like/Vote buttons in the panel (off by default). */
  // @implements COM-3003
  voteEnabled?: boolean;
  /** Whether the product owner enabled Boost in the feedback widget (off by default). */
  // @implements COM-3087
  boostEnabled?: boolean;
  /** Optional owner-configured Boost settings (mode, payment channel, slider bounds). */
  // @implements COM-3087
  boostConfig?: BoostConfig;
  /**
   * Optional owner payment-channel handler invoked when a user submits a Boost.
   * The product owner's payment channel handles the payment directly; spec-editor
   * never processes payment credentials or takes a share.
   */
  // @implements COM-3088
  onBoostPayment?: (
    handoff: BoostPaymentHandoff,
  ) => Promise<BoostPaymentConfirmation | void> | BoostPaymentConfirmation | void;
  hotkey?: string;
  button?: boolean;
  /** Floating button behavior: `"panel"` opens the request list (default), `"pick"` starts DOM element pointing directly. */
  buttonAction?: "panel" | "pick";
  note?: boolean;
  /** How long the success toast stays up before auto-dismissing (ms, default
   * 5000). `0` keeps it until dismissed. */
  successToastMs?: number;
  state?: () => StateData | Promise<StateData> | undefined | Promise<undefined>;
  screenshot?: () => Promise<ScreenshotHookResult> | ScreenshotHookResult;
  specId?: (el: ElementLike) => string | null;
  onCaptured?: (result: CaptureResult) => void;
  redact?: RegExp;
  /** Queue cap for offline retries (default 20). Exposed for tests. */
  queueCap?: number;
}

export interface SpecEditorSdk {
  start(): void;
  stop(): void;
  capture(el: Element, note?: string): Promise<CaptureResult | void>;
  status(id: string): Promise<BreakpointStatus>;
  // @implements COM-3004
  listRequests(): Promise<FeedbackRequestsResponse>;
  // @implements COM-3004
  voteRequest(requestId: string): Promise<FeedbackVoteResult>;
  // @implements COM-3004
  suggestMatchingRequests(query: string): Promise<FeedbackRequestItem[]>;
  // @implements COM-3003
  // @implements COM-3004
  // @implements COM-3088
  openFeedbackPanel(): Promise<void>;
  // @implements COM-3088
  getBoostConfig(forceRefresh?: boolean): Promise<BoostConfig>;
  // @implements COM-3088
  estimateBoost(requestId: string, amount: number): Promise<BoostDeliveryEstimate>;
  // @implements COM-3088
  boostRequest(
    requestId: string,
    amount: number,
    estimate?: BoostDeliveryEstimate | null,
  ): Promise<BoostSubmitResult | null>;
  // @implements COM-3088
  fetchBoostAccount(): Promise<BoostAccountSummary>;
  // @implements COM-3088
  reallocateBoostBalance(targetRequestId: string, amount: number): Promise<BoostReallocateResult>;
  // @implements COM-3088
  requestBoostPayout(amount: number, note?: string): Promise<BoostPayoutRequestResult>;
  destroy(): void;
  readonly sessionId: string;
}
