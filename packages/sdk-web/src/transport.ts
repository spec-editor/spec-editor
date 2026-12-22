import type {
  BoostAccountEntry,
  BoostAccountSummary,
  BoostConfig,
  BoostDeliveryEstimate,
  BoostPaymentChannel,
  BoostPayoutRequestResult,
  BoostReallocateResult,
  BoostSubmitResult,
  BoostTimeMode,
  BreakpointStatus,
  CaptureResult,
  FeedbackRequestItem,
  FeedbackRequestsResponse,
  FeedbackVoteResult,
} from "./types.ts";

export function hooksUrl(endpoint: string): string {
  return `${endpoint.replace(/\/+$/, "")}/hooks/breakpoint`;
}

export function statusUrl(endpoint: string, id: string): string {
  return `${hooksUrl(endpoint)}/${encodeURIComponent(id)}/status`;
}

// @implements COM-3004
export function requestsUrl(endpoint: string, app?: string): string {
  const base = `${hooksUrl(endpoint)}/requests`;
  const trimmed = app?.trim();
  return trimmed ? `${base}?app=${encodeURIComponent(trimmed)}` : base;
}

// @implements COM-3004
export function voteUrl(endpoint: string, requestId: string): string {
  return `${hooksUrl(endpoint)}/requests/${encodeURIComponent(requestId)}/vote`;
}

// @implements COM-3088
export function boostConfigUrl(endpoint: string): string {
  return `${hooksUrl(endpoint)}/boost/config`;
}

// @implements COM-3088
export function boostEstimateUrl(
  endpoint: string,
  requestId: string,
  amountUsd: number,
  mode?: BoostTimeMode,
): string {
  const params = new URLSearchParams({
    request_id: requestId,
    amount_usd: String(amountUsd),
  });
  if (mode) params.set("mode", mode);
  return `${hooksUrl(endpoint)}/boost/estimate?${params.toString()}`;
}

// @implements COM-3088
export function boostSubmitUrl(endpoint: string): string {
  return `${hooksUrl(endpoint)}/boost/submit`;
}

// @implements COM-3088
export function boostAccountUrl(endpoint: string, userId: string): string {
  const params = new URLSearchParams({ user_id: userId });
  return `${hooksUrl(endpoint)}/boost/account?${params.toString()}`;
}

// @implements COM-3088
export function boostReallocateUrl(endpoint: string): string {
  return `${hooksUrl(endpoint)}/boost/reallocate`;
}

// @implements COM-3088
export function boostPayoutUrl(endpoint: string): string {
  return `${hooksUrl(endpoint)}/boost/payout`;
}

function toHex(buf: ArrayBuffer): string {
  return Array.from(new Uint8Array(buf))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

/**
 * `X-Signature: sha256=<hex hmac-sha256 of the raw body>`, computed with
 * WebCrypto. Skips silently (returns `undefined`) when no secret is
 * configured or `crypto.subtle` is unavailable in this environment.
 */
export async function computeSignature(secret: string | undefined, body: string): Promise<string | undefined> {
  if (!secret) return undefined;
  const subtle = (globalThis as { crypto?: Crypto }).crypto?.subtle;
  if (!subtle) return undefined;
  try {
    const encoder = new TextEncoder();
    const key = await subtle.importKey("raw", encoder.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, [
      "sign",
    ]);
    const signature = await subtle.sign("HMAC", key, encoder.encode(body));
    return `sha256=${toHex(signature)}`;
  } catch {
    return undefined;
  }
}

function extractError(json: unknown, fallback: string): string {
  if (json && typeof json === "object" && "error" in json) {
    const value = (json as { error: unknown }).error;
    if (typeof value === "string" && value) return value;
  }
  return fallback;
}

// @implements COM-3201
export function buildHeaders(token?: string, signature?: string): Record<string, string> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
  };
  if (token) headers.Authorization = `Bearer ${token}`;
  if (signature) headers["X-Signature"] = signature;
  return headers;
}

export interface SendOutcome {
  ok: boolean;
  /** True when `fetch` itself rejected (offline, DNS, connection refused, ...). */
  networkError: boolean;
  status?: number;
  result?: CaptureResult;
  error?: string;
}

/** Fire-and-report POST; never throws — network failures are reported, not raised. */
export async function postJson(url: string, headers: Record<string, string>, body: string): Promise<SendOutcome> {
  let response: Response;
  try {
    response = await fetch(url, { method: "POST", headers, body });
  } catch {
    return { ok: false, networkError: true };
  }

  let json: unknown;
  try {
    json = await response.json();
  } catch {
    json = undefined;
  }

  if (response.ok) {
    return { ok: true, networkError: false, status: response.status, result: json as CaptureResult };
  }
  const error = extractError(json, `HTTP ${response.status}`);
  return { ok: false, networkError: false, status: response.status, error };
}

export async function fetchStatus(endpoint: string, token: string, id: string): Promise<BreakpointStatus> {
  const response = await fetch(statusUrl(endpoint, id), {
    headers: { Authorization: `Bearer ${token}` },
  });
  let json: unknown;
  try {
    json = await response.json();
  } catch {
    json = undefined;
  }
  if (!response.ok) {
    throw new Error(extractError(json, `HTTP ${response.status}`));
  }
  return json as BreakpointStatus;
}

// @implements COM-3004
export async function fetchFeedbackRequests(
  endpoint: string,
  token: string,
  app?: string,
): Promise<FeedbackRequestsResponse> {
  const response = await fetch(requestsUrl(endpoint, app), {
    headers: { Authorization: `Bearer ${token}` },
  });
  let json: unknown;
  try {
    json = await response.json();
  } catch {
    json = undefined;
  }
  if (!response.ok) {
    throw new Error(extractError(json, `HTTP ${response.status}`));
  }
  const obj = (json && typeof json === "object" ? json : {}) as Record<string, unknown>;
  const requests = Array.isArray(obj.requests) ? (obj.requests as FeedbackRequestItem[]) : [];
  return {
    requests,
    vote_enabled: Boolean(obj.vote_enabled),
  };
}

// @implements COM-3004
export async function postFeedbackVote(
  endpoint: string,
  token: string,
  requestId: string,
  userId: string,
  secret?: string,
): Promise<FeedbackVoteResult> {
  const body = JSON.stringify({ user_id: userId });
  const signature = await computeSignature(secret, body);
  const headers = buildHeaders(token, signature);
  const response = await fetch(voteUrl(endpoint, requestId), {
    method: "POST",
    headers,
    body,
  });
  let json: unknown;
  try {
    json = await response.json();
  } catch {
    json = undefined;
  }
  if (!response.ok) {
    throw new Error(extractError(json, `HTTP ${response.status}`));
  }
  return json as FeedbackVoteResult;
}

// @implements COM-3088
export function buildOwnerCheckoutUrl(
  channel: BoostPaymentChannel,
  params: { requestId: string; userId: string; amount: number; currency: string },
): string | null {
  const rawUrl = channel.checkout_url?.trim();
  if (!rawUrl) return null;
  try {
    const parsed = new URL(rawUrl);
    parsed.searchParams.set("request_id", params.requestId);
    parsed.searchParams.set("amount", String(params.amount));
    parsed.searchParams.set("currency", params.currency);
    parsed.searchParams.set("user_id", params.userId);
    return parsed.toString();
  } catch {
    return rawUrl;
  }
}

function normalizeBoostAccount(raw: unknown, fallbackUserId: string): BoostAccountSummary {
  const obj = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const currency = typeof obj.currency === "string" && obj.currency ? obj.currency : undefined;

  let entries: BoostAccountEntry[];
  if (Array.isArray(obj.entries)) {
    entries = obj.entries as BoostAccountEntry[];
  } else {
    const assembled: BoostAccountEntry[] = [];
    const boosts = Array.isArray(obj.boosts) ? (obj.boosts as Array<Record<string, unknown>>) : [];
    for (const b of boosts) {
      assembled.push({
        id: String(b.boost_id ?? b.id ?? ""),
        kind: "boost",
        amount: Number(b.amount ?? b.amount_usd ?? 0),
        currency,
        request_id: b.request_id ? String(b.request_id) : null,
        request_title: b.request_title ? String(b.request_title) : null,
        created_at: String(b.created_at ?? ""),
        reason: b.refund_reason ? String(b.refund_reason) : null,
        status: b.status ? String(b.status) : null,
      });
    }
    const returns = Array.isArray(obj.returns) ? (obj.returns as Array<Record<string, unknown>>) : [];
    for (const r of returns) {
      assembled.push({
        id: String(r.return_id ?? r.id ?? ""),
        kind: "refund",
        amount: Number(r.amount ?? r.amount_usd ?? 0),
        currency,
        request_id: r.request_id ? String(r.request_id) : null,
        request_title: r.request_title ? String(r.request_title) : null,
        created_at: String(r.created_at ?? ""),
        reason: r.reason ? String(r.reason) : null,
        status: r.status ? String(r.status) : null,
      });
    }
    const reallocs = Array.isArray(obj.reallocations)
      ? (obj.reallocations as Array<Record<string, unknown>>)
      : [];
    for (const r of reallocs) {
      assembled.push({
        id: String(r.reallocation_id ?? r.id ?? ""),
        kind: "reallocation",
        amount: Number(r.amount ?? r.amount_usd ?? 0),
        currency,
        request_id: r.target_request_id
          ? String(r.target_request_id)
          : r.request_id
            ? String(r.request_id)
            : null,
        request_title: r.request_title ? String(r.request_title) : null,
        created_at: String(r.created_at ?? ""),
        reason: null,
        status: null,
      });
    }
    const payouts = Array.isArray(obj.payout_requests)
      ? (obj.payout_requests as Array<Record<string, unknown>>)
      : [];
    for (const p of payouts) {
      assembled.push({
        id: String(p.payout_id ?? p.id ?? ""),
        kind: "payout_request",
        amount: Number(p.amount ?? p.amount_usd ?? 0),
        currency,
        request_id: null,
        request_title: null,
        created_at: String(p.created_at ?? ""),
        reason: p.note ? String(p.note) : null,
        status: p.status ? String(p.status) : null,
      });
    }
    assembled.sort((a, b) => a.created_at.localeCompare(b.created_at));
    entries = assembled;
  }

  return {
    user_id: String(obj.user_id ?? fallbackUserId),
    currency,
    available_balance: Number(obj.available_balance ?? obj.available_balance_usd ?? 0),
    total_boosted: Number(obj.total_boosted ?? obj.total_boosted_usd ?? 0),
    total_returned: Number(obj.total_returned ?? obj.total_returned_usd ?? 0),
    entries,
  };
}

// @implements COM-3088
export async function fetchBoostConfig(endpoint: string, token: string): Promise<BoostConfig> {
  const response = await fetch(boostConfigUrl(endpoint), {
    headers: { Authorization: `Bearer ${token}` },
  });
  let json: unknown;
  try {
    json = await response.json();
  } catch {
    json = undefined;
  }
  if (!response.ok) {
    throw new Error(extractError(json, `HTTP ${response.status}`));
  }
  const obj = (json && typeof json === "object" ? json : {}) as Record<string, unknown>;
  const mode: BoostTimeMode = obj.mode === "committed_date" ? "committed_date" : "estimate";
  const rawDateConfirm = obj.date_confirmation ?? obj.confirmation_policy;
  const dateConfirmation =
    rawDateConfirm === "owner_confirmed" || rawDateConfirm === "calculated"
      ? rawDateConfirm
      : undefined;
  const rawChannel = obj.payment_channel;
  const paymentChannel =
    rawChannel && typeof rawChannel === "object" ? (rawChannel as BoostPaymentChannel) : null;

  return {
    enabled: Boolean(obj.enabled),
    mode,
    date_confirmation: dateConfirmation,
    payment_channel: paymentChannel,
    currency: typeof obj.currency === "string" && obj.currency ? obj.currency : undefined,
    min_amount: typeof obj.min_amount === "number" ? obj.min_amount : undefined,
    max_amount: typeof obj.max_amount === "number" ? obj.max_amount : undefined,
    step_amount: typeof obj.step_amount === "number" ? obj.step_amount : undefined,
    default_amount: typeof obj.default_amount === "number" ? obj.default_amount : undefined,
  };
}

// @implements COM-3088
export async function fetchBoostEstimate(
  endpoint: string,
  token: string,
  requestId: string,
  amountUsd: number,
  mode?: BoostTimeMode,
): Promise<BoostDeliveryEstimate> {
  const response = await fetch(boostEstimateUrl(endpoint, requestId, amountUsd, mode), {
    headers: { Authorization: `Bearer ${token}` },
  });
  let json: unknown;
  try {
    json = await response.json();
  } catch {
    json = undefined;
  }
  if (!response.ok) {
    throw new Error(extractError(json, `HTTP ${response.status}`));
  }
  const obj = (json && typeof json === "object" ? json : {}) as Record<string, unknown>;
  const resolvedMode: BoostTimeMode =
    obj.mode === "committed_date" ? "committed_date" : "estimate";
  const confirmationStatus = typeof obj.confirmation_status === "string" ? obj.confirmation_status : undefined;
  const confirmationPolicy = typeof obj.confirmation_policy === "string" ? obj.confirmation_policy : undefined;
  const dateConfirmed =
    obj.date_confirmed !== undefined
      ? Boolean(obj.date_confirmed)
      : confirmationStatus === "confirmed";
  const requiresOwnerConfirmation =
    obj.requires_owner_confirmation !== undefined
      ? Boolean(obj.requires_owner_confirmation)
      : confirmationPolicy === "owner_confirmed" || confirmationStatus === "pending_owner_confirmation";
  const paymentKind: "donation" | "payment" =
    obj.payment_kind === "payment" || obj.payment_kind === "donation"
      ? obj.payment_kind
      : resolvedMode === "committed_date"
        ? "payment"
        : "donation";

  return {
    request_id: String(obj.request_id ?? requestId),
    amount: Number(obj.amount ?? obj.amount_usd ?? amountUsd),
    currency: typeof obj.currency === "string" && obj.currency ? obj.currency : undefined,
    mode: resolvedMode,
    estimated_seconds: Number(obj.estimated_seconds ?? 0),
    committed_date: obj.committed_date ? String(obj.committed_date) : null,
    date_confirmed: dateConfirmed,
    requires_owner_confirmation: requiresOwnerConfirmation,
    payment_kind: paymentKind,
  };
}

// @implements COM-3088
export interface PostBoostSubmitParams {
  requestId: string;
  userId: string;
  amount: number;
  currency?: string;
  mode: BoostTimeMode;
  committedDate?: string | null;
  channel: BoostPaymentChannel;
  paymentReference?: string;
  checkoutUrl?: string | null;
}

// @implements COM-3088
export async function postBoostSubmit(
  endpoint: string,
  token: string,
  params: PostBoostSubmitParams,
  secret?: string,
): Promise<BoostSubmitResult> {
  const payload: Record<string, unknown> = {
    request_id: params.requestId,
    user_id: params.userId,
    amount_usd: params.amount,
    currency: params.currency ?? "USD",
    mode: params.mode,
    committed_date: params.committedDate ?? null,
    payment_channel: {
      provider: params.channel.provider,
      ...(params.channel.account_id ? { account_id: params.channel.account_id } : {}),
      ...(params.channel.label ? { label: params.channel.label } : {}),
    },
  };
  if (params.paymentReference) {
    payload.payment_reference = params.paymentReference;
  }

  const body = JSON.stringify(payload);
  const signature = await computeSignature(secret, body);
  const headers = buildHeaders(token, signature);
  const response = await fetch(boostSubmitUrl(endpoint), {
    method: "POST",
    headers,
    body,
  });
  let json: unknown;
  try {
    json = await response.json();
  } catch {
    json = undefined;
  }
  if (!response.ok) {
    throw new Error(extractError(json, `HTTP ${response.status}`));
  }
  const obj = (json && typeof json === "object" ? json : {}) as Record<string, unknown>;
  const resolvedMode: BoostTimeMode =
    obj.mode === "committed_date" ? "committed_date" : params.mode;

  return {
    boost_id: String(obj.boost_id ?? obj.id ?? ""),
    request_id: String(obj.request_id ?? params.requestId),
    amount: Number(obj.amount ?? obj.amount_usd ?? params.amount),
    currency: typeof obj.currency === "string" && obj.currency ? obj.currency : params.currency,
    mode: resolvedMode,
    committed_date: obj.committed_date ? String(obj.committed_date) : params.committedDate ?? null,
    date_confirmed: obj.date_confirmed !== undefined ? Boolean(obj.date_confirmed) : undefined,
    checkout_url:
      obj.checkout_url !== undefined
        ? (obj.checkout_url ? String(obj.checkout_url) : null)
        : (params.checkoutUrl ?? null),
  };
}

// @implements COM-3088
export async function fetchBoostAccount(
  endpoint: string,
  token: string,
  userId: string,
): Promise<BoostAccountSummary> {
  const response = await fetch(boostAccountUrl(endpoint, userId), {
    headers: { Authorization: `Bearer ${token}` },
  });
  let json: unknown;
  try {
    json = await response.json();
  } catch {
    json = undefined;
  }
  if (!response.ok) {
    throw new Error(extractError(json, `HTTP ${response.status}`));
  }
  return normalizeBoostAccount(json, userId);
}

// @implements COM-3088
export async function postBoostReallocate(
  endpoint: string,
  token: string,
  userId: string,
  targetRequestId: string,
  amountUsd: number,
  secret?: string,
): Promise<BoostReallocateResult> {
  const body = JSON.stringify({
    user_id: userId,
    target_request_id: targetRequestId,
    amount_usd: amountUsd,
  });
  const signature = await computeSignature(secret, body);
  const headers = buildHeaders(token, signature);
  const response = await fetch(boostReallocateUrl(endpoint), {
    method: "POST",
    headers,
    body,
  });
  let json: unknown;
  try {
    json = await response.json();
  } catch {
    json = undefined;
  }
  if (!response.ok) {
    throw new Error(extractError(json, `HTTP ${response.status}`));
  }
  const obj = (json && typeof json === "object" ? json : {}) as Record<string, unknown>;
  return {
    target_request_id: String(obj.target_request_id ?? targetRequestId),
    amount: Number(obj.amount ?? obj.amount_usd ?? amountUsd),
    available_balance: Number(obj.available_balance ?? obj.available_balance_usd ?? 0),
    account: obj.account ? normalizeBoostAccount(obj.account, userId) : undefined,
  };
}

// @implements COM-3088
export async function postBoostPayoutRequest(
  endpoint: string,
  token: string,
  userId: string,
  amountUsd: number,
  note?: string,
  secret?: string,
): Promise<BoostPayoutRequestResult> {
  const payload: Record<string, unknown> = {
    user_id: userId,
    amount_usd: amountUsd,
  };
  if (note) payload.note = note;

  const body = JSON.stringify(payload);
  const signature = await computeSignature(secret, body);
  const headers = buildHeaders(token, signature);
  const response = await fetch(boostPayoutUrl(endpoint), {
    method: "POST",
    headers,
    body,
  });
  let json: unknown;
  try {
    json = await response.json();
  } catch {
    json = undefined;
  }
  if (!response.ok) {
    throw new Error(extractError(json, `HTTP ${response.status}`));
  }
  const obj = (json && typeof json === "object" ? json : {}) as Record<string, unknown>;
  return {
    payout_id: String(obj.payout_id ?? ""),
    amount: Number(obj.amount ?? obj.amount_usd ?? amountUsd),
    status: String(obj.status ?? "requested"),
    available_balance: Number(obj.available_balance ?? obj.available_balance_usd ?? 0),
    account: obj.account ? normalizeBoostAccount(obj.account, userId) : undefined,
  };
}
