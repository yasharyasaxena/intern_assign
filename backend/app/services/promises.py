from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_engine
from app.models import Invoice, PaymentPromise
from app.services.lifecycle import TERMINAL, audit, outstanding, parse_amount, recalculate, review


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


def expire_promises(now=None):
    from app.email.outbound.jobs import verified_reply_pending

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
            if verified_reply_pending(session, invoice):
                continue
            for promise in session.scalars(select(PaymentPromise).where(
                PaymentPromise.invoice_id == invoice.id, PaymentPromise.status == "ACTIVE",
                PaymentPromise.promised_date < today,
            )):
                promise.status = "OVERDUE"
                reason = f"INR {promise.amount_inr} promised by {promise.promised_date} is overdue"
                review(session, invoice, "PROMISE_OVERDUE", reason, promise.source_message_id)
                audit(session, invoice, "PROMISE_OVERDUE", reason)
            recalculate(session, invoice, now)
