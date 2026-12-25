from decimal import Decimal

from sqlalchemy import select

from app.models import PaymentAllocation, PaymentClaim, PaymentPromise, ReviewTask
from app.services.lifecycle import (
    Conflict,
    TERMINAL,
    audit,
    finish,
    open_reviews,
    outstanding,
    parse_amount,
    recalculate,
)


def payment_tasks(session, task):
    return list(session.scalars(select(ReviewTask).where(
        ReviewTask.source_message_id == task.source_message_id,
        ReviewTask.kind == "PAYMENT_REVIEW", ReviewTask.status == "OPEN",
    ).order_by(ReviewTask.invoice_id)))


def resolve_payment(session, task, tasks, invoices, payload, now):
    invoice = invoices[task.invoice_id]
    action = payload.action
    note = (payload.note or "").strip()
    claim = session.scalar(select(PaymentClaim).where(
        PaymentClaim.source_message_id == task.source_message_id,
    ).with_for_update())
    if claim is None or claim.status != "PENDING":
        raise Conflict("Payment claim is no longer pending")
    if action not in ("confirm_payment", "confirm_partial_payment", "payment_not_received"):
        raise ValueError("Choose a payment verification action")
    confirmation = action != "payment_not_received"
    previously_allocated = session.scalar(select(PaymentAllocation.id).where(
        PaymentAllocation.claim_id == claim.id,
    ).limit(1)) is not None
    resolved_ids = {invoice.id}
    if confirmation:
        if claim.amount_inr is not None and previously_allocated:
            raise Conflict("The full claimed amount has already been allocated")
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
        resolved_ids = {target.id for target, _ in changes}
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
    for item in tasks:
        if item.status != "OPEN" or item.invoice_id not in resolved_ids:
            continue
        finish(item, note or action, now)
        target = invoices[item.invoice_id]
        audit(session, target, "REVIEW_RESOLVED", note or action.replace("_", " "))
        recalculate(session, target, now, resume=True)
    if not any(item.status == "OPEN" for item in tasks):
        claim.status = "CONFIRMED" if confirmation or previously_allocated else "REJECTED"
        claim.resolved_at = now
