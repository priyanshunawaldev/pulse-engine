export type AccountStatus = "ACTIVE" | "CLOSED" | "FROZEN";
export type TransactionStatus = "PENDING" | "COMPLETED" | "FAILED" | "REVERSED";
export type EntryType = "DEBIT" | "CREDIT";
export type DeliveryStatus = "PENDING" | "PROCESSING" | "DELIVERED" | "FAILED" | "DLQ";

export interface HealthLiveResponse {
  status: string;
  app: string;
  environment: string;
}

export interface HealthReadyPayload {
  status: "ok" | "degraded" | string;
  postgres: "ok" | "unavailable" | "unknown" | string;
  redis: "ok" | "unavailable" | "unknown" | string;
}

export interface HealthCheckSnapshot {
  live: HealthLiveResponse | null;
  ready: HealthReadyPayload | null;
  readyHttpStatus: number | null;
  reachable: boolean;
  latencyMs: number;
  checkedAt: string;
}

export interface Account {
  id: string;
  account_number: string;
  owner_name: string;
  currency: string;
  initial_balance: string;
  balance: string;
  status: AccountStatus;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface AccountCreateRequest {
  owner_name: string;
  currency: string;
  initial_balance: string;
}

export interface CursorPage<T> {
  items: T[];
  next_cursor: string | null;
  has_more: boolean;
}

export type AccountListResponse = CursorPage<Account>;

export interface LedgerEntry {
  id: string;
  transaction_id: string;
  account_id: string;
  amount: string;
  entry_type: EntryType;
  running_balance: string;
  created_at: string;
}

export type LedgerEntryListResponse = CursorPage<LedgerEntry>;

export interface TransactionEntryInput {
  account_id: string;
  amount: string;
  entry_type: EntryType;
}

export interface TransactionCreateRequest {
  idempotency_key: string;
  description?: string | null;
  entries: TransactionEntryInput[];
  metadata?: Record<string, unknown> | null;
}

export interface Transaction {
  id: string;
  idempotency_key: string;
  description: string | null;
  status: TransactionStatus;
  metadata_?: Record<string, unknown> | null;
  metadata?: Record<string, unknown> | null;
  created_at: string;
  entries: LedgerEntry[];
}

export type TransactionListResponse = CursorPage<Transaction>;

export interface WebhookSubscription {
  id: string;
  account_id: string;
  target_url: string;
  event_types: string[];
  secret: string;
  is_active: boolean;
  created_at: string;
}

export interface WebhookSubscriptionCreateRequest {
  account_id: string;
  target_url: string;
  event_types: string[];
}

export type WebhookSubscriptionListResponse = CursorPage<WebhookSubscription>;

export interface WebhookDelivery {
  id: string;
  subscription_id: string;
  transaction_id: string;
  event_type: string;
  payload: Record<string, unknown>;
  attempt_count: number;
  last_attempt_at: string | null;
  next_retry_at: string | null;
  status: DeliveryStatus;
  response_status_code: number | null;
  error_detail: string | null;
  created_at: string;
}

export type WebhookDeliveryListResponse = CursorPage<WebhookDelivery>;
