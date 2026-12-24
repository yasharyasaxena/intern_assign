from datetime import UTC, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.ai.classifier import classify_reply
from app.ai.schemas import ClassificationError
from app.core.database import get_engine
from app.email.inbound.matching import _address, _headers, _recipients, _safe_match, clean_body
from app.email.inbound.receiving import ReceivingError, _retrieve
from app.models import (
    ActivityLog,
    EmailMessage,
    InboundEvent,
    Invoice,
    MessageInvoice,
    ReplyAnalysis,
)


MAX_ATTEMPTS = 5
INDIA = timezone(timedelta(hours=5, minutes=30))


def _occurred_at(value: object, fallback: datetime) -> datetime:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is not None:
                return parsed
        except ValueError:
            pass
    return fallback


def _store_email(
    session: Session, event: InboundEvent
) -> tuple[EmailMessage | None, list[Invoice]]:
    email_id = event.payload["email_id"]
    existing = session.scalar(
        select(EmailMessage).where(
            EmailMessage.provider == "resend",
            EmailMessage.provider_message_id == email_id,
        )
    )
    if existing is not None:
        if existing.inbound_event_id != event.id:
            return None, []
        targets = list(
            session.scalars(
                select(Invoice)
                .join(MessageInvoice, MessageInvoice.invoice_id == Invoice.id)
                .where(MessageInvoice.message_id == existing.id)
                .order_by(Invoice.id)
            )
        )
        return existing, targets
    email = _retrieve(email_id)
    headers = _headers(email)
    sender = _address(email.get("from") or event.payload.get("from"))[:254]
    recipients = _recipients(email, event.payload)
    subject = str(email.get("subject") or event.payload.get("subject") or "")[
        :3000
    ].replace("\x00", "")
    body = clean_body(email.get("text"), email.get("html"))
    targets, ambiguity = _safe_match(
        session, sender, recipients, headers, subject, body
    )
    occurred_at = _occurred_at(email.get("created_at"), event.received_at)
    message_id = session.scalar(
        insert(EmailMessage)
        .values(
            customer_id=targets[0].customer_id if targets else None,
            inbound_event_id=event.id,
            direction="INBOUND",
            provider="resend",
            provider_message_id=email_id,
            message_id=email.get("message_id") or event.payload.get("message_id"),
            in_reply_to=headers.get("in-reply-to"),
            sender=sender,
            recipients=recipients,
            subject=subject,
            body=body,
            occurred_at=occurred_at,
        )
        .on_conflict_do_nothing(index_elements=["provider", "provider_message_id"])
        .returning(EmailMessage.id)
    )
    if message_id is None:
        return None, []
    message = session.get(EmailMessage, message_id)
    if not targets:
        session.add(
            ActivityLog(
                message_id=message_id,
                event_type="REPLY_UNMATCHED",
                reason=ambiguity,
            )
        )
        return message, []
    for invoice in targets:
        session.add(MessageInvoice(message_id=message_id, invoice_id=invoice.id))
        session.add(
            ActivityLog(
                invoice_id=invoice.id,
                message_id=message_id,
                event_type="REPLY_RECEIVED",
                reason="Received a reply from the mapped customer inbox",
            )
        )
    if headers.get("auto-submitted", "no").lower().split(";")[0].strip() != "no":
        model = "automatic"
        session.add(
            ReplyAnalysis(
                message_id=message_id,
                model=model,
                result=_other_reply(targets),
            )
        )
    return message, targets


def _other_reply(targets: list[Invoice]) -> dict:
    return {
        "invoices": [
            {
                "invoice_no": invoice.invoice_no,
                "intent": "other",
                "promises": [],
                "dispute_reason": None,
            }
            for invoice in targets
        ],
        "claimed_amount": None,
        "payment_reference": None,
    }


def _classify(session: Session, message: EmailMessage, targets: list[Invoice]) -> None:
    from app.services.replies import apply_reply

    existing = session.scalar(
        select(ReplyAnalysis).where(ReplyAnalysis.message_id == message.id)
    )
    if existing:
        apply_reply(session, message, existing.result)
        return
    if not message.body:
        model = "automatic"
        analysis = _other_reply(targets)
    else:
        model, analysis = classify_reply(
            subject=message.subject,
            body=message.body,
            received_local=message.occurred_at.astimezone(INDIA).isoformat(),
            invoices=[
                {
                    "invoice_no": invoice.invoice_no,
                    "status": invoice.status.value,
                    "outstanding": str(invoice.amount_inr - invoice.paid_amount_inr),
                }
                for invoice in targets
            ],
        )
    session.add(
        ReplyAnalysis(message_id=message.id, model=model[:100], result=analysis)
    )
    session.flush()
    apply_reply(session, message, analysis)


def tick() -> None:
    """Process one due webhook and retain failures for bounded retries."""
    now = datetime.now(UTC)
    with Session(get_engine()) as session, session.begin():
        event = session.scalar(
            select(InboundEvent)
            .where(
                InboundEvent.provider == "resend",
                InboundEvent.processed_at.is_(None),
                InboundEvent.attempts < MAX_ATTEMPTS,
                InboundEvent.available_at <= now,
            )
            .order_by(InboundEvent.available_at, InboundEvent.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if event is None:
            return
        event.attempts += 1
        try:
            with session.begin_nested():
                message, targets = _store_email(session, event)
            if message is not None and targets:
                with session.begin_nested():
                    _classify(session, message, targets)
        except (ReceivingError, ClassificationError, ValueError) as exc:
            event.last_error = str(exc)[:500]
            if event.attempts >= MAX_ATTEMPTS:
                session.add(
                    ActivityLog(
                        event_type="REPLY_PROCESSING_FAILED",
                        reason=event.last_error,
                        details={"inbound_event_id": event.id},
                    )
                )
            else:
                event.available_at = now + timedelta(
                    seconds=15 * 2 ** (event.attempts - 1)
                )
        else:
            event.processed_at = now
            event.last_error = None
