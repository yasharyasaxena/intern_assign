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

export type Decision =
  | { action: "confirm_payment" | "payment_not_received" | "resolve_dispute" | "resume" }
  | { action: "close"; note: string }
  | { action: "confirm_partial_payment"; amount: number; promisedDate?: string };
