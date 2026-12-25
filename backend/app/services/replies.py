from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Dispute, EmailMessage, Invoice, InvoiceStatus, PaymentClaim
from app.services.lifecycle import (
    TERMINAL,
    audit,
    finish,
    open_reviews,
    parse_amount,
    recalculate,
    review,
)
from app.services.promises import _record_promises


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
    active = {invoice.invoice_no for invoice in invoices if invoice.status not in TERMINAL and invoice.status != InvoiceStatus.READY}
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
            audit(session, invoice, "REPLY_LOGGED", "Invoice is no longer eligible for chasing", message)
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
