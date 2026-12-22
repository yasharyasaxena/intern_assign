"use client";

import { useState, type FormEvent } from "react";
import Icon from "./icons";
import { dateLabel, money, statuses, timeLabel } from "./presentation";
import type { ActivityEntry, Decision, Invoice, Status } from "./types";

export function StatusBadge({ status }: { status: Status }) {
  const { label, color } = statuses[status];
  return <span className={`status status-${color}`}><span />{label}</span>;
}

export function Timeline({ entries }: { entries: ActivityEntry[] }) {
  return (
    <ol className="timeline">
      {entries.map((entry) => (
        <li key={entry.id}>
          <span className="timeline-marker"><Icon name="activity" size={15} /></span>
          <div>
            <div className="timeline-heading"><strong>{entry.title}</strong><time dateTime={entry.timestamp}>{timeLabel(entry.timestamp)}</time></div>
            <div className="muted">{[entry.invoiceId, entry.customer].filter(Boolean).join(" · ")}</div>
            <p>{entry.reason}</p>
          </div>
        </li>
      ))}
    </ol>
  );
}

export function InvoiceDetail({
  invoice, onClose, onDecision,
}: {
  invoice: Invoice;
  onClose?: () => void;
  onDecision?: (id: string, decision: Decision) => Promise<void>;
}) {
  const outstanding = invoice.outstanding ?? invoice.amount;
  const history = invoice.history ?? [];
  return (
    <section className="surface detail" aria-label="Invoice details">
      <header className="detail-header">
        <div>
          <div className="detail-reference"><span>{invoice.id}</span><StatusBadge status={invoice.status} /></div>
          <h2>{invoice.customer}</h2>
        </div>
        {onClose && <button type="button" className="icon-button" onClick={onClose} aria-label="Close invoice details"><Icon name="close" size={18} /></button>}
      </header>
      <dl className="invoice-facts">
        <div><dt>Outstanding</dt><dd className="money">{money(outstanding)}</dd></div>
        <div><dt>Due date</dt><dd>{dateLabel(invoice.due)}</dd></div>
        {invoice.claimedAmount !== undefined && <div><dt>Claimed payment</dt><dd className="money">{money(invoice.claimedAmount)}</dd></div>}
        {invoice.promisedAmount !== undefined && <div><dt>Promised amount</dt><dd className="money">{money(invoice.promisedAmount)}</dd></div>}
        {invoice.promisedDate && <div><dt>Promised date</dt><dd>{dateLabel(invoice.promisedDate)}</dd></div>}
        {invoice.nextAction && <div><dt>Next action</dt><dd>{invoice.nextAction}</dd></div>}
      </dl>
      <div className="detail-section">
        <h3>Customer reply</h3>
        {invoice.reply ? <blockquote>{invoice.reply}</blockquote> : <p className="muted">No customer reply recorded.</p>}
        {invoice.reason && <><h3>Agent assessment</h3><p>{invoice.reason}</p></>}
      </div>
      <DecisionControls key={invoice.id + invoice.status} invoice={invoice} onDecision={onDecision} />
      <div className="detail-section">
        <h3>Invoice history</h3>
        {history.length ? <Timeline entries={history} /> : <p className="muted">No invoice activity recorded.</p>}
      </div>
    </section>
  );
}

function DecisionControls({ invoice, onDecision }: {
  invoice: Invoice;
  onDecision?: (id: string, decision: Decision) => Promise<void>;
}) {
  const [form, setForm] = useState<"close" | "partial" | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const outstanding = invoice.outstanding ?? invoice.amount;
  const canConfirmPartial = outstanding > 0.01;

  async function submit(decision: Decision) {
    if (!onDecision || pending) return;
    setError("");
    setPending(true);
    try {
      await onDecision(invoice.id, decision);
      setForm(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The decision could not be saved.");
    } finally {
      setPending(false);
    }
  }

  function submitForm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    if (form === "close") {
      const note = String(fields.get("note") ?? "").trim();
      if (!note) {
        setError("Enter a note explaining why you are closing this invoice.");
        return;
      }
      void submit({ action: "close", note });
      return;
    }
    const amount = Number(fields.get("amount"));
    if (!Number.isFinite(amount) || amount <= 0 || amount >= outstanding) {
      setError("Enter a received amount smaller than the outstanding balance.");
      return;
    }
    const promisedDate = String(fields.get("promisedDate") ?? "");
    void submit({ action: "confirm_partial_payment", amount, promisedDate: promisedDate || undefined });
  }

  const { status } = invoice;
  if (status !== "PAYMENT_REVIEW" && status !== "DISPUTED" && status !== "PROMISE_OVERDUE" && status !== "NO_REPLY" && status !== "NO_ACTIONABLE_REPLY") return null;
  const blocked = !onDecision || pending;
  return (
    <div className="detail-section decisions">
      <h3>Review decision</h3>
      {!onDecision && <p className="muted">Decisions are unavailable until the workspace is connected to invoice actions.</p>}
      {!form && (
        <div className="decision-buttons">
          {status === "PAYMENT_REVIEW" ? (
            <>
              <button type="button" className="button primary" disabled={blocked} onClick={() => void submit({ action: "confirm_payment" })}>Confirm full payment</button>
              {canConfirmPartial && <button type="button" className="button" disabled={blocked} onClick={() => { setForm("partial"); setError(""); }}>Record partial payment</button>}
              <button type="button" className="button" disabled={blocked} onClick={() => void submit({ action: "payment_not_received" })}>Payment not received</button>
            </>
          ) : (
            <>
              <button type="button" className="button primary" disabled={blocked} onClick={() => void submit({ action: status === "DISPUTED" ? "resolve_dispute" : "resume" })}>{status === "DISPUTED" ? "Resolve and resume" : "Resume chasing"}</button>
              <button type="button" className="button" disabled={blocked} onClick={() => { setForm("close"); setError(""); }}>Close invoice</button>
            </>
          )}
        </div>
      )}
      {form && (
        <form onSubmit={submitForm} className="decision-form">
          {form === "close" ? (
            <label>Closing note<textarea name="note" required rows={3} disabled={pending} /></label>
          ) : (
            <>
              <label>Amount received (INR)<input name="amount" type="number" min="0.01" step="0.01" max={Math.round(outstanding * 100 - 1) / 100} defaultValue={invoice.claimedAmount && invoice.claimedAmount < outstanding ? invoice.claimedAmount : undefined} required disabled={pending} /></label>
              <label>Remaining balance promised date (optional)<input name="promisedDate" type="date" defaultValue={invoice.promisedDate} disabled={pending} /></label>
            </>
          )}
          <div className="decision-buttons">
            <button type="submit" className="button primary" disabled={blocked}>{form === "close" ? "Close invoice" : "Confirm partial payment"}</button>
            <button type="button" className="button" disabled={pending} onClick={() => { setForm(null); setError(""); }}>Cancel</button>
          </div>
        </form>
      )}
      {pending && <p role="status">Saving decision…</p>}
      {error && <p className="form-error" role="alert">{error}</p>}
    </div>
  );
}
