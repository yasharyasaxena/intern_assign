from datetime import UTC, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.ai.classifier import classify_reply
from app.ai.schemas import ClassificationError
from app.core.database import get_engine
from app.email import simulation
from app.email.inbound.matching import Match, _address, _headers, _recipients, _safe_match, clean_body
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
) -> tuple[EmailMessage | None, Match | None]:
    email_id = event.payload["email_id"]
    existing = session.scalar(
        select(EmailMessage).where(
            EmailMessage.provider == event.provider,
            EmailMessage.provider_message_id == email_id,
        )
    )
    if existing is not None:
        if existing.inbound_event_id != event.id:
            return None, None
        # Reuse the verified context, never broaden a retry to newly imported invoices.
        context = event.payload.get("_verified_match")
        if context is None:
            ids = list(session.scalars(select(MessageInvoice.invoice_id).where(
                MessageInvoice.message_id == existing.id
            )))
            context = {"ids": ids, "original": None}
        rows = list(session.scalars(select(Invoice).where(
            Invoice.customer_id == existing.customer_id, Invoice.id.in_(context["ids"])
        ).order_by(Invoice.id)))
        if not rows or len(rows) != len(context["ids"]):
            raise ValueError("Stored reply context is unavailable")
        return existing, Match(
            existing.customer_id, context["original"], rows,
            context.get("automatic", False), tuple(context.get("thread", [])),
        )
    if event.provider == "simulation":
        simulation.require_simulation(session)
        email = event.payload
        inboxes, domain = simulation.inboxes(session), simulation.DOMAIN
    else:
        email = _retrieve(email_id)
        inboxes, domain = None, None
    headers = _headers(email)
    sender = _address(email.get("from") or event.payload.get("from"))[:254]
    recipients = _recipients(email, event.payload)
    subject = str(email.get("subject") or event.payload.get("subject") or "")[
        :3000
    ].replace("\x00", "")
    body = clean_body(email.get("text"), email.get("html"))
    match, ambiguity = _safe_match(
        session, sender, recipients, headers, subject, body,
        inboxes=inboxes, inbound_domain=domain,
    )
    occurred_at = _occurred_at(email.get("created_at"), event.received_at)
    message_id = session.scalar(
        insert(EmailMessage)
        .values(
            customer_id=match.customer_id if match else None,
            inbound_event_id=event.id,
            direction="INBOUND",
            provider=event.provider,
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
        return None, None
    message = session.get(EmailMessage, message_id)
    if not match:
        session.add(
            ActivityLog(
                message_id=message_id,
                event_type="REPLY_UNMATCHED",
                reason=ambiguity,
            )
        )
        return message, None
    event.payload = {**event.payload, "_verified_match": {
        "ids": [row.id for row in match.candidates],
        "original": match.original,
        "automatic": match.automatic,
        "thread": list(match.thread),
    }}
    return message, match


def _classify(session: Session, message: EmailMessage, match: Match) -> None:
    from app.services.replies import apply_reply

    candidates = match.candidates
    existing = session.scalar(select(ReplyAnalysis).where(ReplyAnalysis.message_id == message.id))
    if existing:
        analysis = existing.result
    elif not message.body or match.automatic:
        model = "automatic"
        analysis = {
            "invoices": [{"invoice_no": match.original, "intent": "other",
                          "promises": [], "dispute_reason": None}] if match.original else [],
            "claimed_amount": None, "payment_reference": None,
        }
    else:
        model, analysis = classify_reply(
            subject=message.subject, body=message.body,
            received_local=message.occurred_at.astimezone(INDIA).isoformat(),
            **match.classifier_context(),
        )
    if not existing:
        session.add(ReplyAnalysis(message_id=message.id, model=model[:100], result=analysis))
    numbers = {item["invoice_no"] for item in analysis["invoices"]}
    if not numbers or any(item["reference_type"] == "ambiguous" for item in analysis.get("statements", [])):
        session.add(ActivityLog(message_id=message.id, event_type="AMBIGUOUS_REPLY",
                                reason="Unresolved invoice reference. Only clear statements were applied."))
    for invoice in candidates:
        if invoice.invoice_no in numbers:
            session.execute(insert(MessageInvoice).values(
                message_id=message.id, invoice_id=invoice.id
            ).on_conflict_do_nothing())
            session.add(ActivityLog(invoice_id=invoice.id, message_id=message.id,
                                    event_type="REPLY_RECEIVED",
                                    reason="Received a reply from the mapped customer inbox"))
    session.flush()
    apply_reply(session, message, analysis)


def providers() -> tuple[str, ...]:
    return ("resend", "simulation") if simulation.enabled() else ("resend",)


def tick() -> None:
    """Process one due webhook and retain failures for bounded retries."""
    now = datetime.now(UTC)
    with Session(get_engine()) as session, session.begin():
        event = session.scalar(
            select(InboundEvent)
            .where(
                InboundEvent.provider.in_(providers()),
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
                message, match = _store_email(session, event)
            if message is not None and match:
                with session.begin_nested():
                    _classify(session, message, match)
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
