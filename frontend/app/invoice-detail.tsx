"use client";

import { useState, type FormEvent } from "react";
import Conversation from "./conversation";
import Icon from "./icons";
import { dateLabel, money, statuses, timeLabel } from "./presentation";
import type { ActivityEntry, Decision, Invoice, Review, Status } from "./types";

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
  invoice, review, onClose, onDecision,
}: {
  invoice: Invoice;
  review?: Review;
  onClose?: () => void;
  onDecision?: (id: string, decision: Decision) => Promise<void>;
}) {
  const outstanding = invoice.outstanding ?? invoice.amount;
  const history = invoice.history ?? [];
  const reply = review?.reply ?? invoice.reply;
  const reason = review?.reason ?? invoice.reason;
  const claimedAmount = review?.claimedAmount ?? invoice.claimedAmount;
  const promisedAmount = review?.promiseAmount ?? invoice.promisedAmount;
  const promisedDate = review?.promiseDate ?? invoice.promisedDate;
  return (
    <section className="surface detail" aria-label="Invoice details">
      <header className="detail-header">
        <div>
          <div className="detail-reference"><span>{invoice.invoiceNumber}</span><StatusBadge status={review?.status ?? invoice.status} /></div>
          <h2>{invoice.customer}</h2>
        </div>
        {onClose && <button type="button" className="icon-button" onClick={onClose} aria-label="Close invoice details"><Icon name="close" size={18} /></button>}
      </header>
      <dl className="invoice-facts">
        <div><dt>Outstanding</dt><dd className="money">{money(outstanding)}</dd></div>
        <div><dt>Due date</dt><dd>{dateLabel(invoice.due)}</dd></div>
        {claimedAmount != null && <div><dt>Claimed payment</dt><dd className="money">{money(claimedAmount)}</dd></div>}
        {promisedAmount != null && <div><dt>Promised amount</dt><dd className="money">{money(promisedAmount)}</dd></div>}
        {promisedDate && <div><dt>Promised date</dt><dd>{dateLabel(promisedDate)}</dd></div>}
        {invoice.nextAction && <div><dt>Next action</dt><dd>{timeLabel(invoice.nextAction)}</dd></div>}
      </dl>
      <div className="detail-section">
        <h3>Customer reply</h3>
        {reply ? <blockquote>{reply}</blockquote> : <p className="muted">No customer reply recorded.</p>}
        {reason && <><h3>Agent assessment</h3><p>{reason}</p></>}
      </div>
      {review && <DecisionControls key={review.id} invoice={invoice} review={review} onDecision={onDecision} />}
      <Conversation key={invoice.id} invoiceId={invoice.id} />
      <div className="detail-section">
        <h3>Invoice history</h3>
        {history.length ? <Timeline entries={history} /> : <p className="muted">No invoice activity recorded.</p>}
      </div>
    </section>
  );
}

function DecisionControls({ invoice, review, onDecision }: {
  invoice: Invoice;
  review: Review;
  onDecision?: (id: string, decision: Decision) => Promise<void>;
}) {
  const [form, setForm] = useState<"close" | "partial" | "allocate" | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const outstanding = invoice.outstanding ?? invoice.amount;
  const candidates = review.allocationCandidates ?? [];
  const requiresAllocation = candidates.length > 1;
  const canConfirmFull = review.claimedAmount == null || review.claimedAmount === outstanding;
  const canConfirmPartial = !requiresAllocation && outstanding > 0.01 &&
    (review.claimedAmount == null || review.claimedAmount < outstanding);

  async function submit(decision: Decision) {
    if (!onDecision || pending) return;
    setError("");
    setPending(true);
    try {
      await onDecision(review.id, decision);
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
    if (form === "allocate") {
      const allocations = candidates.flatMap((candidate) => {
        const amount = Number(fields.get(candidate.invoiceId));
        return amount > 0 ? [{ invoiceId: candidate.invoiceId, amount: amount.toFixed(2) }] : [];
      });
      const allocatedCents = allocations.reduce((total, allocation) => total + Math.round(Number(allocation.amount) * 100), 0);
      if (!allocations.length || (review.claimedAmount != null && allocatedCents !== Math.round(review.claimedAmount * 100))) {
        setError(review.claimedAmount == null ? "Enter at least one amount received." : "Allocate the full claimed receipt across the invoices.");
        return;
      }
      void submit({ action: "confirm_payment", allocations });
      return;
    }
    const amount = Number(fields.get("amount"));
    if (!Number.isFinite(amount) || amount <= 0 || amount >= outstanding) {
      setError("Enter a received amount smaller than the outstanding balance.");
      return;
    }
    if (review.claimedAmount != null && Math.round(amount * 100) !== Math.round(review.claimedAmount * 100)) {
      setError("Enter the amount recorded on the payment claim.");
      return;
    }
    void submit({ action: "confirm_partial_payment", amount: amount.toFixed(2) });
  }

  const { status } = review;
  const blocked = !onDecision || pending;
  return (
    <div className="detail-section decisions">
      <h3>Review decision</h3>
      {status === "PAYMENT_REVIEW" && review.fullyAllocated && (
        <p className="muted">The full claimed amount was allocated to other invoices. No amount remains for {invoice.invoiceNumber}.</p>
      )}
      {!onDecision && <p className="muted">Decisions are unavailable until the workspace is connected to invoice actions.</p>}
      {!form && (
        <div className="decision-buttons">
          {status === "PAYMENT_REVIEW" ? (
            <>
              {!review.fullyAllocated && (requiresAllocation || canConfirmFull) && <button type="button" className="button primary" disabled={blocked} onClick={() => {
                if (requiresAllocation) {
                  setForm("allocate");
                  setError("");
                } else {
                  void submit({ action: "confirm_payment" });
                }
              }}>{requiresAllocation ? "Allocate payment" : "Confirm full payment"}</button>}
              {!review.fullyAllocated && canConfirmPartial && <button type="button" className="button" disabled={blocked} onClick={() => { setForm("partial"); setError(""); }}>Record partial payment</button>}
              <button type="button" className="button" disabled={blocked} onClick={() => void submit({ action: "payment_not_received" })}>Payment not received for {invoice.invoiceNumber}</button>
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
          ) : form === "allocate" ? (
            <>
              <p className="muted">Enter amounts only for invoices you want to confirm. Blank or zero amounts leave those invoices under review.</p>
              {candidates.map((candidate) => (
                <label key={candidate.invoiceId}>{candidate.invoiceNumber} · {money(candidate.outstanding)} outstanding<input name={candidate.invoiceId} type="number" min="0" step="0.01" max={candidate.outstanding} disabled={pending} /></label>
              ))}
            </>
          ) : (
            <label>Amount received (INR)<input name="amount" type="number" min="0.01" step="0.01" max={Math.round(outstanding * 100 - 1) / 100} defaultValue={review.claimedAmount ?? undefined} required disabled={pending} /></label>
          )}
          <div className="decision-buttons">
            <button type="submit" className="button primary" disabled={blocked}>{form === "close" ? "Close invoice" : form === "allocate" ? "Confirm allocation" : "Confirm partial payment"}</button>
            <button type="button" className="button" disabled={pending} onClick={() => { setForm(null); setError(""); }}>Cancel</button>
          </div>
        </form>
      )}
      {pending && <p role="status">Saving decision…</p>}
      {error && <p className="form-error" role="alert">{error}</p>}
    </div>
  );
}
