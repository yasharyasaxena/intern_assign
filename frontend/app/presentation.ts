import type { Status } from "./types";

export const statuses: Record<Status, { label: string; color: string }> = {
  PAYMENT_REVIEW: { label: "Payment review", color: "blue" },
  DISPUTED: { label: "Disputed", color: "rose" },
  PROMISE_OVERDUE: { label: "Missed promise", color: "amber" },
  NO_REPLY: { label: "No reply", color: "violet" },
  NO_ACTIONABLE_REPLY: { label: "No actionable reply", color: "violet" },
  READY: { label: "Ready", color: "neutral" },
  CHASING: { label: "Chasing", color: "blue" },
  PROMISED: { label: "Promised", color: "amber" },
  PAID: { label: "Paid", color: "green" },
  CLOSED: { label: "Closed", color: "neutral" },
};

const inr = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  minimumFractionDigits: 0,
  maximumFractionDigits: 2,
});
const dateFormat = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const timeFormat = new Intl.DateTimeFormat("en-IN", {
  day: "numeric", month: "short", year: "numeric", hour: "numeric", minute: "2-digit", timeZone: "Asia/Kolkata",
});
const calendarFormat = new Intl.DateTimeFormat("sv-SE", { dateStyle: "short", timeZone: "Asia/Kolkata" });

export function money(amount: number) {
  return inr.format(amount);
}

export function dateLabel(value?: string) {
  return formatDate(dateFormat, value);
}

export function timeLabel(value?: string | null) {
  return formatDate(timeFormat, value);
}

export function calendarDate(value: string) {
  return formatDate(calendarFormat, value);
}

function formatDate(formatter: Intl.DateTimeFormat, value?: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : formatter.format(date);
}
