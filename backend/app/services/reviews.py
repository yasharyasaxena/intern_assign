from datetime import UTC, datetime

from sqlalchemy import select

from app.models import Dispute, Invoice, InvoiceStatus, PaymentPromise, ReviewTask
from app.services.lifecycle import Conflict, TERMINAL, audit, finish, open_reviews, recalculate
from app.services.payments import payment_tasks, resolve_payment


def resolve(session, task_id, payload, now=None):
    now = now or datetime.now(UTC)
    task = session.get(ReviewTask, task_id)
    if task is None or task.invoice_id is None:
        raise LookupError("Review task not found")
    payment = task.kind == "PAYMENT_REVIEW"
    tasks = payment_tasks(session, task) if payment else [task]
    ids = {item.invoice_id for item in tasks} | {task.invoice_id}
    invoices = {invoice.id: invoice for invoice in session.scalars(select(Invoice).where(
        Invoice.id.in_(ids),
    ).order_by(Invoice.id).with_for_update())}
    for item in tasks + [task]:
        session.refresh(item)
    invoice = invoices[task.invoice_id]
    if task.status != "OPEN" or invoice.status in TERMINAL:
        raise Conflict("This review has already been resolved")
    if payment:
        return resolve_payment(session, task, tasks, invoices, payload, now)

    action = payload.action
    note = (payload.note or "").strip()
    if task.kind == "DISPUTED":
        allowed = {"resolve_dispute", "close"}
    elif task.kind in ("PROMISE_OVERDUE", "NO_REPLY", "NO_ACTIONABLE_REPLY"):
        allowed = {"resume", "close"}
    else:
        allowed = set()
    if action not in allowed:
        raise ValueError("Action is unavailable for this review")
    if action == "close" and not note:
        raise ValueError("Enter a closure note")
    finish(task, note or action, now)
    if task.kind == "DISPUTED":
        for dispute in session.scalars(select(Dispute).where(
            Dispute.invoice_id == invoice.id, Dispute.source_message_id == task.source_message_id,
            Dispute.status == "OPEN",
        )):
            dispute.status = "CLOSED" if action == "close" else "RESOLVED"
            dispute.resolved_at = now
    if action == "close":
        invoice.status = InvoiceStatus.CLOSED
        invoice.next_action_at = None
        for item in open_reviews(session, invoice):
            finish(item, note, now)
        for promise in session.scalars(select(PaymentPromise).where(
            PaymentPromise.invoice_id == invoice.id, PaymentPromise.status.in_(("ACTIVE", "OVERDUE")),
        )):
            promise.status = "CANCELLED"
        audit(session, invoice, "INVOICE_CLOSED", note)
    else:
        if task.kind == "PROMISE_OVERDUE":
            for promise in session.scalars(select(PaymentPromise).where(
                PaymentPromise.invoice_id == invoice.id,
                PaymentPromise.status.in_(("ACTIVE", "OVERDUE")),
            )):
                promise.status = "CANCELLED"
            for item in open_reviews(session, invoice):
                if item.kind == "PROMISE_OVERDUE":
                    finish(item, "Reviewer resumed chasing", now)
        audit(session, invoice, "REVIEW_RESOLVED", note or action.replace("_", " "))
        recalculate(session, invoice, now, resume=True)
