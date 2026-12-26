export type Status =
  | "READY" | "CHASING" | "PROMISED" | "DISPUTED" | "PAYMENT_REVIEW"
  | "NO_REPLY" | "NO_ACTIONABLE_REPLY" | "PROMISE_OVERDUE" | "PAID" | "CLOSED";

export interface ActivityEntry {
  id: string;
  invoiceId: string;
  timestamp: string;
  title: string;
  reason: string;
  customer?: string;
}

export interface Invoice {
  id: string;
  invoiceNumber: string;
  customer: string;
  amount: number;
  status: Status;
  due: string;
  outstanding?: number;
  reason?: string;
  reply?: string;
  promisedDate?: string;
  promisedAmount?: number;
  claimedAmount?: number;
  lastCommunication?: string;
  nextAction?: string;
  progress?: number;
  history?: ActivityEntry[];
}

export type ReviewStatus = "PAYMENT_REVIEW" | "DISPUTED" | "PROMISE_OVERDUE" | "NO_REPLY" | "NO_ACTIONABLE_REPLY";

export interface Review {
  id: string;
  invoiceId: string;
  status: ReviewStatus;
  reason: string;
  createdAt?: string;
  reply?: string | null;
  claimedAmount?: number | null;
  fullyAllocated?: boolean;
  allocationCandidates?: { invoiceId: string; invoiceNumber: string; outstanding: number }[];
  promiseDate?: string | null;
  promiseAmount?: number | null;
}

export interface WorkspaceData {
  invoices: Invoice[];
  activity: ActivityEntry[];
  reviews: Review[];
}

export interface AutomationStatus {
  paused: boolean;
  ready: number;
  chasing: number;
  configured: boolean;
  configurationError?: string | null;
  capacityWarning?: string | null;
  recipientSource?: "csv" | "test" | null;
}

export type Decision =
  | { action: "confirm_payment"; allocations?: { invoiceId: string; amount: string }[] }
  | { action: "payment_not_received" | "resolve_dispute" | "resume" }
  | { action: "close"; note: string }
  | { action: "confirm_partial_payment"; amount: string };

export interface FailedJob {
  id: string;
  direction: "inbound" | "outbound";
  invoiceNumber?: string | null;
  reason: string;
  retryable: boolean;
  dismissible?: boolean;
  affectedInvoices?: string[];
}

export interface WorkerStatus {
  lastHeartbeat: string | null;
  lastSuccess: string | null;
  state: "online" | "offline" | "degraded";
  lastError: string | null;
}

export interface AutomationHealth {
  worker: WorkerStatus;
  replyWorker?: WorkerStatus;
  activeReplies?: number;
  oldestPendingReplySeconds?: number | null;
  pendingReplies: number;
  sentEmails: number;
  failedInbound: number;
  failedOutbound: number;
  failedJobs: FailedJob[];
}

export interface InvoiceMessage {
  id: string;
  direction: "INBOUND" | "OUTBOUND";
  subject: string;
  body: string;
  occurredAt: string;
  deliveryStatus?: string | null;
}
