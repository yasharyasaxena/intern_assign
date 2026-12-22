"""Invoice rules shared by inbound processing, promises, and human review."""

import re
from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_engine
from app.models import (
    ActivityLog, Dispute, EmailMessage, Invoice, InvoiceStatus, PaymentAllocation,
    PaymentClaim, PaymentPromise, ReviewTask,
)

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
            from app.outbound import resume_invoice

            resume_invoice(session, invoice, now)
    if invoice.status != old:
        audit(session, invoice, "STATUS_CHANGED", f"{old.value} → {invoice.status.value}")


def _record_promises(session, invoice, message, entries, claimed):
    remaining = outstanding(invoice) - claimed
    proposals = []
    missed_field = False
    for entry in entries:
        try:
            promised_date = date.fromisoformat(entry.get("date") or "")
        except (TypeError, ValueError):
            missed_field = True
            continue
        if promised_date < message.occurred_at.astimezone(ZoneInfo("Asia/Kolkata")).date():
            missed_field = True
            continue
        amount = entry.get("amount")
        if amount == "remaining" and missed_field:
            continue
        amount = (
            remaining if amount == "remaining" or (amount is None and len(entries) == 1)
            else parse_amount(amount)
        )
        if amount is None or amount <= 0 or amount > remaining:
            return False
        proposals.append((promised_date, amount))
        remaining -= amount
    if not proposals:
        return False
    for promise in session.scalars(select(PaymentPromise).where(
        PaymentPromise.invoice_id == invoice.id, PaymentPromise.status == "ACTIVE",
    )):
        promise.status = "CANCELLED"
    for promised_date, amount in proposals:
        session.add(PaymentPromise(
            invoice_id=invoice.id, source_message_id=message.id,
            promised_date=promised_date, amount_inr=amount,
        ))
        audit(session, invoice, "PROMISE_RECORDED", f"INR {amount} promised by {promised_date}", message)
    return True


def apply_reply(session: Session, message: EmailMessage, analysis: dict) -> None:
    entries = analysis.get("invoices") or []
    if message.customer_id is None or not entries:
        return
    invoice_numbers = {entry["invoice_no"] for entry in entries}
    invoices = list(session.scalars(select(Invoice).where(
        Invoice.customer_id == message.customer_id, Invoice.invoice_no.in_(invoice_numbers),
    ).order_by(Invoice.id).with_for_update()))
    if len(invoices) != len(invoice_numbers):
        return
    active = {invoice.invoice_no for invoice in invoices if invoice.status not in TERMINAL}
    pay_targets = {
        entry["invoice_no"] for entry in entries
        if entry["intent"] == "payment_claim" and entry["invoice_no"] in active
    }
    claimed = parse_amount(analysis.get("claimed_amount"))
    if pay_targets:
        session.add(PaymentClaim(
            source_message_id=message.id, amount_inr=claimed,
            payment_reference=analysis.get("payment_reference"),
        ))
    for invoice in invoices:
        if invoice.invoice_no not in active:
            audit(session, invoice, "REPLY_LOGGED", "Invoice was already settled or closed", message)
            continue
        relevant = [entry for entry in entries if entry["invoice_no"] == invoice.invoice_no]
        promises = [part for entry in relevant if entry["intent"] == "promise_to_pay"
                    for part in entry.get("promises") or []]
        disputes = [entry.get("dispute_reason") or "Customer disputes the invoice"
                    for entry in relevant if entry["intent"] == "dispute"]
        payment = invoice.invoice_no in pay_targets
        if payment:
            review(session, invoice, "PAYMENT_REVIEW", "Customer says payment was made", message.id)
        if disputes:
            reason = "\n".join(dict.fromkeys(disputes))
            session.add(Dispute(invoice_id=invoice.id, source_message_id=message.id, reason=reason))
            review(session, invoice, "DISPUTED", reason, message.id)
        reserved = claimed if payment and len(pay_targets) == 1 and claimed else Decimal("0")
        recorded = False
        if not payment or (len(pay_targets) == 1 and claimed is not None):
            recorded = _record_promises(session, invoice, message, promises, reserved)
        elif promises:
            audit(session, invoice, "PROMISE_UNALLOCATED", "Promise depends on payment allocation", message)
        if payment or disputes or recorded:
            for task in open_reviews(session, invoice):
                if task.kind in ("NO_REPLY", "NO_ACTIONABLE_REPLY"):
                    finish(task, "Customer sent an actionable reply", datetime.now(UTC))
            audit(session, invoice, "REPLY_APPLIED", "Recorded the customer reply and its actions", message)
            recalculate(session, invoice, datetime.now(UTC))
        else:
            audit(session, invoice, "REPLY_LOGGED", "Reply did not establish an actionable commitment", message)


def finish(task, note, now):
    task.status = "RESOLVED"
    task.resolution = note
    task.resolved_at = now


def expire_promises(now=None):
    now = now or datetime.now(UTC)
    today = now.astimezone(ZoneInfo("Asia/Kolkata")).date()
    with Session(get_engine()) as session, session.begin():
        due = select(PaymentPromise.invoice_id).where(
            PaymentPromise.status == "ACTIVE", PaymentPromise.promised_date < today,
        )
        invoices = session.scalars(select(Invoice).where(
            Invoice.id.in_(due), Invoice.status.not_in(TERMINAL),
        ).order_by(Invoice.id).with_for_update(skip_locked=True))
        for invoice in invoices:
            for promise in session.scalars(select(PaymentPromise).where(
                PaymentPromise.invoice_id == invoice.id, PaymentPromise.status == "ACTIVE",
                PaymentPromise.promised_date < today,
            )):
                promise.status = "OVERDUE"
                reason = f"INR {promise.amount_inr} promised by {promise.promised_date} is overdue"
                review(session, invoice, "PROMISE_OVERDUE", reason, promise.source_message_id)
                audit(session, invoice, "PROMISE_OVERDUE", reason)
            recalculate(session, invoice, now)


def payment_tasks(session, task):
    return list(session.scalars(select(ReviewTask).where(
        ReviewTask.source_message_id == task.source_message_id,
        ReviewTask.kind == "PAYMENT_REVIEW", ReviewTask.status == "OPEN",
    ).order_by(ReviewTask.invoice_id)))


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
    action = payload.action
    note = (payload.note or "").strip()
    if payment:
        claim = session.scalar(select(PaymentClaim).where(
            PaymentClaim.source_message_id == task.source_message_id,
        ).with_for_update())
        if claim is None or claim.status != "PENDING":
            raise Conflict("Payment claim is no longer pending")
        if action not in ("confirm_payment", "confirm_partial_payment", "payment_not_received"):
            raise ValueError("Choose a payment verification action")
        confirmation = action != "payment_not_received"
        if confirmation:
            allowed = {str(item.invoice_id): invoices[item.invoice_id] for item in tasks
                       if item.status == "OPEN" and invoices[item.invoice_id].status not in TERMINAL}
            allocations = [(item.invoiceId, item.amount) for item in payload.allocations or []]
            if not allocations:
                if action == "confirm_partial_payment":
                    allocations = [(str(invoice.id), payload.amount)]
                elif len(allowed) == 1:
                    allocations = [(str(invoice.id), claim.amount_inr or outstanding(invoice))]
                else:
                    raise ValueError("Allocate the payment across the selected invoices")
            seen = set()
            total = Decimal("0")
            changes = []
            for invoice_id, raw in allocations:
                target = allowed.get(invoice_id)
                value = parse_amount(raw)
                if target is None or invoice_id in seen or value is None or value > outstanding(target):
                    raise ValueError("Each allocation must be unique, positive, and within the invoice balance")
                seen.add(invoice_id)
                changes.append((target, value))
                total += value
            if claim.amount_inr is not None and total != claim.amount_inr:
                raise ValueError("Allocations must add up to the claimed payment amount")
            for target, value in changes:
                target.paid_amount_inr += value
                session.add(PaymentAllocation(claim_id=claim.id, invoice_id=target.id, amount_inr=value))
                # Only credit a promise automatically when the payment meets the next full instalment.
                for promise in session.scalars(select(PaymentPromise).where(
                    PaymentPromise.invoice_id == target.id, PaymentPromise.status.in_(("ACTIVE", "OVERDUE")),
                    PaymentPromise.source_message_id.is_distinct_from(claim.source_message_id),
                ).order_by(PaymentPromise.promised_date, PaymentPromise.id)):
                    if value < promise.amount_inr:
                        break
                    value -= promise.amount_inr
                    promise.status = "FULFILLED"
                if session.scalar(select(PaymentPromise.id).where(
                    PaymentPromise.invoice_id == target.id, PaymentPromise.status == "OVERDUE",
                ).limit(1)) is None:
                    for item in open_reviews(session, target):
                        if item.kind == "PROMISE_OVERDUE":
                            finish(item, "Overdue promise fulfilled", now)
                audit(session, target, "PAYMENT_CONFIRMED", note or "Reviewer confirmed the payment allocation")
            claim.status = "CONFIRMED"
        else:
            claim.status = "REJECTED"
        claim.resolved_at = now
        for item in tasks:
            if item.status != "OPEN":
                continue
            finish(item, note or action, now)
            target = invoices[item.invoice_id]
            audit(session, target, "REVIEW_RESOLVED", note or action.replace("_", " "))
            recalculate(session, target, now, resume=True)
        return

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
