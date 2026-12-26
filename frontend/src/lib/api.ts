import type {
  Account,
  AccountCreateRequest,
  AccountListResponse,
  DeliveryStatus,
  HealthCheckSnapshot,
  HealthLiveResponse,
  HealthReadyPayload,
  LedgerEntryListResponse,
  Transaction,
  TransactionCreateRequest,
  TransactionListResponse,
  WebhookDeliveryListResponse,
  WebhookSubscription,
  WebhookSubscriptionCreateRequest,
  WebhookSubscriptionListResponse,
} from "../types/ledger";

export const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || "/api").replace(/\/$/, "");

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: string[];
  readonly rawBody: unknown;

  constructor(params: {
    status: number;
    message: string;
    code?: string;
    details?: string[];
    rawBody?: unknown;
  }) {
    super(params.message);
    this.name = "ApiError";
    this.status = params.status;
    this.code = params.code ?? `HTTP_${params.status}`;
    this.details = params.details ?? [];
    this.rawBody = params.rawBody;
  }
}

interface ValidationDetailItem {
  loc?: (string | number)[];
  msg?: string;
}

/**
 * Normalize FastAPI error payloads into a consistent ApiError while preserving HTTP status.
 * Handles:
 * - { detail: "..." }
 * - { detail: { status: "degraded", ... } }
 * - { error: { code, message, details: [{ loc, msg }] } }
 * - plain text / empty responses
 */
export function normalizeApiError(status: number, body: unknown): ApiError {
  if (body && typeof body === "object") {
    const record = body as Record<string, unknown>;

    if (record.error && typeof record.error === "object") {
      const errObj = record.error as Record<string, unknown>;
      const code = typeof errObj.code === "string" ? errObj.code : `HTTP_${status}`;
      const baseMsg =
        typeof errObj.message === "string"
          ? errObj.message
          : "Request failed validation.";
      const detailList: string[] = [];
      if (Array.isArray(errObj.details)) {
        for (const item of errObj.details as ValidationDetailItem[]) {
          if (item && typeof item === "object") {
            const loc = Array.isArray(item.loc)
              ? item.loc.filter((part) => part !== "body").join(".")
              : "";
            const msg = typeof item.msg === "string" ? item.msg : JSON.stringify(item);
            detailList.push(loc ? `${loc}: ${msg}` : msg);
          } else if (typeof item === "string") {
            detailList.push(item);
          }
        }
      }
      const message = detailList.length > 0 ? detailList.join(" · ") : baseMsg;
      return new ApiError({ status, code, message, details: detailList, rawBody: body });
    }

    if (typeof record.detail === "string") {
      return new ApiError({
        status,
        code: `HTTP_${status}`,
        message: record.detail,
        rawBody: body,
      });
    }

    if (record.detail && typeof record.detail === "object") {
      const detailRecord = record.detail as Record<string, unknown>;
      const message =
        typeof detailRecord.status === "string"
          ? `Service ${detailRecord.status} (postgres=${String(detailRecord.postgres ?? "unknown")}, redis=${String(detailRecord.redis ?? "unknown")})`
          : JSON.stringify(detailRecord);
      return new ApiError({ status, code: `HTTP_${status}`, message, rawBody: body });
    }
  }

  if (typeof body === "string" && body.trim().length > 0) {
    return new ApiError({
      status,
      code: `HTTP_${status}`,
      message: body.trim(),
      rawBody: body,
    });
  }

  return new ApiError({
    status,
    code: `HTTP_${status}`,
    message: `Request failed with HTTP ${status}.`,
    rawBody: body,
  });
}

async function parseResponseBody(response: Response, { strictJson = false } = {}): Promise<unknown> {
  if (response.status === 204) return null;
  const contentType = response.headers.get("content-type") ?? "";
  if (contentType.includes("application/json")) {
    if (strictJson) {
      return response.json();
    }
    return response.json().catch(() => null);
  }
  return response.text().catch(() => null);
}

/**
 * Public unauthenticated health probe used on `/` and in the console top bar.
 */
export async function fetchHealthSnapshot(): Promise<HealthCheckSnapshot> {
  const started = performance.now();
  const checkedAt = new Date().toISOString();

  try {
    const [liveRes, readyRes] = await Promise.all([
      fetch(`${API_BASE_URL}/health/live`, { headers: { Accept: "application/json" } }),
      fetch(`${API_BASE_URL}/health/ready`, { headers: { Accept: "application/json" } }),
    ]);

    const latencyMs = Math.round(performance.now() - started);
    const liveJson = (await parseResponseBody(liveRes)) as HealthLiveResponse | null;
    const readyBody = (await parseResponseBody(readyRes)) as
      | (HealthReadyPayload & { detail?: HealthReadyPayload })
      | null;

    // FastAPI returns { status, postgres, redis } on 200 and { detail: { status, postgres, redis } } on 503
    const readyPayload: HealthReadyPayload | null = readyBody
      ? readyBody.detail ?? readyBody
      : null;

    return {
      live: liveRes.ok ? liveJson : null,
      ready: readyPayload,
      readyHttpStatus: readyRes.status,
      reachable: true,
      latencyMs,
      checkedAt,
    };
  } catch {
    return {
      live: null,
      ready: null,
      readyHttpStatus: null,
      reachable: false,
      latencyMs: Math.round(performance.now() - started),
      checkedAt,
    };
  }
}

export type TokenGetter = () => Promise<string | null>;

export interface PulseApiClient {
  listAccounts(params?: { limit?: number; cursor?: string | null }): Promise<AccountListResponse>;
  createAccount(payload: AccountCreateRequest): Promise<Account>;
  closeAccount(accountId: string): Promise<Account>;
  getAccountLedger(
    accountId: string,
    params?: { limit?: number; cursor?: string | null },
  ): Promise<LedgerEntryListResponse>;

  listTransactions(params?: {
    limit?: number;
    cursor?: string | null;
  }): Promise<TransactionListResponse>;
  getTransaction(transactionId: string): Promise<Transaction>;
  createTransaction(payload: TransactionCreateRequest): Promise<Transaction>;
  reverseTransaction(transactionId: string, idempotencyKey?: string): Promise<Transaction>;

  listWebhooks(params?: {
    accountId?: string | null;
    limit?: number;
    cursor?: string | null;
  }): Promise<WebhookSubscriptionListResponse>;
  createWebhook(payload: WebhookSubscriptionCreateRequest): Promise<WebhookSubscription>;
  deactivateWebhook(subscriptionId: string): Promise<void>;
  getWebhookDeliveries(
    subscriptionId: string,
    params?: { status?: DeliveryStatus | null; limit?: number; cursor?: string | null },
  ): Promise<WebhookDeliveryListResponse>;
}

function buildQuery(params: Record<string, string | number | null | undefined>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") {
      sp.set(k, String(v));
    }
  }
  const qs = sp.toString();
  return qs ? `?${qs}` : "";
}

export function createApiClient(getToken: TokenGetter): PulseApiClient {
  async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const token = await getToken();
    const headers = new Headers(init.headers);
    headers.set("Accept", "application/json");
    if (init.body && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
    if (token) {
      headers.set("Authorization", `Bearer ${token}`);
    }

    const response = await fetch(`${API_BASE_URL}${path}`, { ...init, headers });
    const body = await parseResponseBody(response, { strictJson: response.ok });

    if (!response.ok) {
      throw normalizeApiError(response.status, body);
    }

    return body as T;
  }

  return {
    listAccounts: ({ limit = 20, cursor } = {}) =>
      request<AccountListResponse>(`/v1/accounts${buildQuery({ limit, cursor })}`),
    createAccount: (payload) =>
      request<Account>("/v1/accounts", { method: "POST", body: JSON.stringify(payload) }),
    closeAccount: (accountId) =>
      request<Account>(`/v1/accounts/${encodeURIComponent(accountId)}/close`, {
        method: "PATCH",
      }),
    getAccountLedger: (accountId, { limit = 50, cursor } = {}) =>
      request<LedgerEntryListResponse>(
        `/v1/accounts/${encodeURIComponent(accountId)}/ledger${buildQuery({ limit, cursor })}`,
      ),

    listTransactions: ({ limit = 20, cursor } = {}) =>
      request<TransactionListResponse>(`/v1/transactions${buildQuery({ limit, cursor })}`),
    getTransaction: (transactionId) =>
      request<Transaction>(`/v1/transactions/${encodeURIComponent(transactionId)}`),
    createTransaction: (payload) =>
      request<Transaction>("/v1/transactions", {
        method: "POST",
        body: JSON.stringify(payload),
      }),
    reverseTransaction: (transactionId, idempotencyKey) => {
      const headers: Record<string, string> = {};
      if (idempotencyKey && idempotencyKey.trim()) {
        headers["Idempotency-Key"] = idempotencyKey.trim();
      }
      return request<Transaction>(
        `/v1/transactions/${encodeURIComponent(transactionId)}/reverse`,
        { method: "POST", headers },
      );
    },

    listWebhooks: ({ accountId, limit = 20, cursor } = {}) =>
      request<WebhookSubscriptionListResponse>(
        `/v1/webhooks${buildQuery({ account_id: accountId, limit, cursor })}`,
      ),
    createWebhook: (payload) =>
      request<WebhookSubscription>("/v1/webhooks", {
        method: "POST",
        body: JSON.stringify(payload),
      }),
    deactivateWebhook: (subscriptionId) =>
      request<void>(`/v1/webhooks/${encodeURIComponent(subscriptionId)}`, {
        method: "DELETE",
      }),
    getWebhookDeliveries: (subscriptionId, { status, limit = 20, cursor } = {}) =>
      request<WebhookDeliveryListResponse>(
        `/v1/webhooks/${encodeURIComponent(subscriptionId)}/deliveries${buildQuery({
          status,
          limit,
          cursor,
        })}`,
      ),
  };
}

/**
 * Fetch accounts across cursor pages (capped at 20 pages / 2,000 accounts) so
 * pickers in Transfers and Webhooks include accounts older than the newest 100.
 */
export async function listAllAccounts(
  api: Pick<PulseApiClient, "listAccounts">,
  maxPages = 20,
): Promise<AccountListResponse> {
  const all: Account[] = [];
  let cursor: string | null = null;
  let hasMore = false;

  for (let page = 0; page < maxPages; page++) {
    const res = await api.listAccounts({ limit: 100, cursor });
    all.push(...res.items);
    hasMore = res.has_more;
    if (!res.has_more || !res.next_cursor) {
      cursor = null;
      break;
    }
    cursor = res.next_cursor;
  }

  return { items: all, next_cursor: cursor, has_more: hasMore };
}
