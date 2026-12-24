import re
from decimal import Decimal

from sqlalchemy import select

from app.models import ActivityLog, InvoiceStatus, PaymentPromise, ReviewTask


TERMINAL = {InvoiceStatus.PAID, InvoiceStatus.CLOSED}
ORDER = ("PAYMENT_REVIEW", "DISPUTED", "PROMISE_OVERDUE", "NO_REPLY", "NO_ACTIONABLE_REPLY")
MONEY = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,2})?")


class Conflict(ValueError):
    pass


def parse_amount(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        return None
    text = str(value).strip()
    if not MONEY.fullmatch(text):
        return None
    amount = Decimal(text)
    return amount if amount > 0 else None


def outstanding(invoice):
    return invoice.amount_inr - invoice.paid_amount_inr


def audit(session, invoice, event, reason, message=None):
    session.add(ActivityLog(
        invoice_id=invoice.id if invoice is not None else None,
        message_id=message.id if message is not None else None,
        event_type=event,
        reason=reason,
    ))


def review(session, invoice, kind, reason, message_id=None):
    session.add(ReviewTask(
        invoice_id=invoice.id, kind=kind, reason=reason, source_message_id=message_id,
    ))


def open_reviews(session, invoice):
    return list(session.scalars(select(ReviewTask).where(
        ReviewTask.invoice_id == invoice.id, ReviewTask.status == "OPEN",
    )))


def recalculate(session, invoice, now, *, resume=False):
    old = invoice.status
    if invoice.status == InvoiceStatus.CLOSED:
        return
    if outstanding(invoice) == 0:
        invoice.status = InvoiceStatus.PAID
        invoice.next_action_at = None
        for task in open_reviews(session, invoice):
            finish(task, "Invoice paid", now)
        for promise in session.scalars(select(PaymentPromise).where(
            PaymentPromise.invoice_id == invoice.id,
            PaymentPromise.status.in_(("ACTIVE", "OVERDUE")),
        )):
            promise.status = "FULFILLED"
    else:
        kinds = {task.kind for task in open_reviews(session, invoice)}
        first = next((kind for kind in ORDER if kind in kinds), None)
        if first:
            invoice.status = InvoiceStatus(first)
            invoice.next_action_at = None
        elif session.scalar(select(PaymentPromise.id).where(
            PaymentPromise.invoice_id == invoice.id, PaymentPromise.status == "ACTIVE",
        ).limit(1)) is not None:
            invoice.status = InvoiceStatus.PROMISED
            invoice.next_action_at = None
        elif resume:
            from app.email.outbound.campaign import resume_invoice

            resume_invoice(session, invoice, now)
    if invoice.status != old:
        audit(session, invoice, "STATUS_CHANGED", f"{old.value} → {invoice.status.value}")


def finish(task, note, now):
    task.status = "RESOLVED"
    task.resolution = note
    task.resolved_at = now
