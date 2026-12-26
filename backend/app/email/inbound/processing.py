import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta, timezone
from threading import Event, Thread
from uuid import uuid4

from sqlalchemy import or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, aliased

from app.ai.classifier import classify_reply
from app.ai.prompts import POLICY
from app.ai.schemas import ClassificationError, SCHEMA
from app.core.database import get_engine
from app.email import simulation
from app.email.inbound.matching import Match, _address, _headers, _recipients, _safe_match, clean_body_with_limit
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
LEASE = timedelta(minutes=5)
logger = logging.getLogger(__name__)


class ContextChangedError(ReceivingError):
    pass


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
    session: Session, event: InboundEvent, email: dict | None = None, *, lock_invoices: bool = False,
) -> tuple[EmailMessage | None, Match | None]:
    email_id = event.payload["email_id"]
    existing = session.scalar(
        select(EmailMessage).where(
            EmailMessage.provider == event.provider,
            EmailMessage.provider_message_id == email_id,
        )
    )
    if existing is not None:
        if existing.inbound_event_id != event.id or existing.customer_id is None:
            return None, None
        # Reuse the verified context, never broaden a retry to newly imported invoices.
        context = event.payload.get("_verified_match")
        if context is None:
            ids = list(session.scalars(select(MessageInvoice.invoice_id).where(
                MessageInvoice.message_id == existing.id
            )))
            context = {"ids": ids, "original": None}
        query = select(Invoice).where(
            Invoice.customer_id == existing.customer_id, Invoice.id.in_(context["ids"])
        ).order_by(Invoice.id)
        if lock_invoices:
            query = query.with_for_update()
        rows = list(session.scalars(query))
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
        inboxes, domain = None, None
    if email is None:
        raise ReceivingError("Missing received reply")
    headers = _headers(email)
    sender = _address(email.get("from") or event.payload.get("from"))[:254]
    recipients = _recipients(email, event.payload)
    full_subject = str(email.get("subject") or event.payload.get("subject") or "")
    subject = full_subject[:3000].replace("\x00", "")
    plain, html = email.get("text"), email.get("html")
    body, truncated = clean_body_with_limit(plain, html)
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
    }, "_input_truncated": truncated or len(full_subject) > 3000}
    event.verified_customer_id = match.customer_id
    return message, match


def _classifier_input(message: EmailMessage, match: Match) -> dict:
    return {
        "subject": message.subject, "body": message.body,
        "received_local": message.occurred_at.astimezone(INDIA).isoformat(),
        **match.classifier_context(),
    }


def _fingerprint(inputs: dict, automatic: bool) -> str:
    encoded = json.dumps([inputs, automatic, POLICY, SCHEMA], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _extract(inputs: dict, automatic: bool) -> tuple[str, dict]:
    if inputs["body"] and not automatic:
        return classify_reply(**inputs)
    original = inputs["original_invoice"]
    return "automatic", {
        "invoices": [{"invoice_no": original, "intent": "other",
                      "promises": [], "dispute_reason": None}] if original else [],
        "claimed_amount": None, "payment_reference": None,
    }


def _apply(session: Session, message: EmailMessage, match: Match, analysis: dict) -> None:
    from app.services.replies import apply_reply

    numbers = {item["invoice_no"] for item in analysis["invoices"]}
    if not numbers or any(item["reference_type"] == "ambiguous" for item in analysis.get("statements", [])):
        session.add(ActivityLog(message_id=message.id, event_type="AMBIGUOUS_REPLY",
                                reason="Unresolved invoice reference. Only clear statements were applied."))
    for invoice in match.candidates:
        if invoice.invoice_no in numbers:
            session.execute(insert(MessageInvoice).values(
                message_id=message.id, invoice_id=invoice.id
            ).on_conflict_do_nothing())
            session.add(ActivityLog(invoice_id=invoice.id, message_id=message.id,
                                    event_type="REPLY_RECEIVED",
                                    reason="Received a reply from the verified customer address"))
    session.flush()
    apply_reply(session, message, analysis)


def providers() -> tuple[str, ...]:
    return ("resend", "simulation") if simulation.enabled() else ("resend",)


def _release(event: InboundEvent) -> None:
    event.claim_token = None
    event.lease_expires_at = None


def _complete(event: InboundEvent, now: datetime) -> None:
    event.stage = "APPLIED"
    event.processed_at = now
    event.last_error = None
    event.stage_attempts = 0
    _release(event)


def _fail(session: Session, event: InboundEvent, error: Exception, now: datetime) -> None:
    event.stage_attempts += 1
    if isinstance(error, ContextChangedError):
        event.payload = {key: value for key, value in event.payload.items() if key != "_resolved_ids"}
    event.last_error = (
        "Could not save reply processing changes." if isinstance(error, SQLAlchemyError) else str(error)[:500]
    )
    _release(event)
    limit = 2 if getattr(error, "invalid_response", False) else MAX_ATTEMPTS
    if (event.stage_attempts >= limit or event.attempts >= 3 * MAX_ATTEMPTS
            or not getattr(error, "retryable", True)):
        event.stage = "FAILED"
        session.add(ActivityLog(
            event_type="REPLY_PROCESSING_FAILED",
            reason=event.last_error,
            details={"inbound_event_id": event.id},
        ))
    else:
        event.stage = "RETRY"
        delay = max(15 * 2 ** (event.stage_attempts - 1), getattr(error, "retry_after", 0) or 0)
        event.available_at = now + timedelta(seconds=delay)


def _has_predecessor(customer_id, received_at, event_id, now: datetime):
    preceding = aliased(InboundEvent)
    return select(preceding.id).where(
        preceding.provider.in_(providers()),
        preceding.processed_at.is_(None),
        tuple_(preceding.received_at, preceding.id) < tuple_(received_at, event_id),
        or_(
            preceding.verified_customer_id == customer_id,
            (
                preceding.verified_customer_id.is_(None)
                & (preceding.stage != "FAILED")
                & or_(preceding.available_at <= now, preceding.lease_expires_at > now)
            ),
        ),
    ).exists()


def _claim(session: Session, now: datetime) -> InboundEvent | None:
    event = session.scalar(
        select(InboundEvent).where(
            InboundEvent.provider.in_(providers()),
            InboundEvent.processed_at.is_(None),
            InboundEvent.stage != "FAILED",
            InboundEvent.available_at <= now,
            or_(InboundEvent.claim_token.is_(None), InboundEvent.lease_expires_at <= now),
            ~_has_predecessor(
                InboundEvent.verified_customer_id, InboundEvent.received_at, InboundEvent.id, now,
            ),
        ).order_by(InboundEvent.received_at, InboundEvent.id).limit(1).with_for_update(skip_locked=True)
    )
    if event is None:
        return None
    if event.claim_token:
        # A crashed worker consumed an attempt. Its result can no longer be committed.
        _fail(session, event, ReceivingError("Reply processing lease expired"), now)
        return None
    event.attempts += 1
    event.claim_token = uuid4().hex
    event.lease_expires_at = now + LEASE
    return event


def _owned(session: Session, event_id: int, token: str) -> InboundEvent | None:
    return session.scalar(select(InboundEvent).where(
        InboundEvent.id == event_id, InboundEvent.claim_token == token,
        InboundEvent.lease_expires_at > datetime.now(UTC),
    ).with_for_update())


def _renew(engine: Engine, stop: Event, event_id: int, token: str) -> None:
    while not stop.wait(30):
        now = datetime.now(UTC)
        try:
            with Session(engine) as session, session.begin():
                updated = session.execute(update(InboundEvent).where(
                    InboundEvent.id == event_id, InboundEvent.claim_token == token,
                    InboundEvent.lease_expires_at > now,
                ).values(lease_expires_at=now + LEASE))
                if not updated.rowcount:
                    return
        except SQLAlchemyError:
            logger.warning("Could not renew reply processing lease for event %d", event_id)


def _process(engine: Engine, event_id: int, token: str, email_id: str, retrieve: bool) -> None:
    email = _retrieve(email_id) if retrieve else None
    with Session(engine) as session, session.begin():
        event = _owned(session, event_id, token)
        if event is None:
            return
        message, match = _store_email(session, event, email)
        if message is None or match is None:
            _complete(event, datetime.now(UTC))
            return
        if event.verified_customer_id is None:
            event.verified_customer_id = match.customer_id
        if session.scalar(select(_has_predecessor(
            event.verified_customer_id, event.received_at, event.id, datetime.now(UTC),
        ))):
            event.stage = "MATCHED"
            event.attempts -= 1
            _release(event)
            return
        inputs = _classifier_input(message, match)
        fingerprint = _fingerprint(inputs, match.automatic)
        automatic = match.automatic
        truncated = event.payload.get("_input_truncated", False)
        message_id = message.id
        stored = session.scalar(select(ReplyAnalysis).where(ReplyAnalysis.message_id == message_id))
        cached = stored is not None and stored.input_fingerprint == fingerprint
        if not cached:
            if stored is not None:
                session.delete(stored)
            if "_resolved_ids" in event.payload:
                event.payload = {key: value for key, value in event.payload.items() if key != "_resolved_ids"}
            event.stage = "CLASSIFYING"
        else:
            event.stage = "CLASSIFIED"

    if not cached:
        if truncated and not automatic:
            raise ReceivingError("Reply exceeded the input limit and needs manual review.", retryable=False)
        model, analysis = _extract(inputs, automatic)
        with Session(engine) as session, session.begin():
            event = _owned(session, event_id, token)
            if event is None:
                return
            message, match = _store_email(session, event)
            if not message or not match or _fingerprint(_classifier_input(message, match), match.automatic) != fingerprint:
                raise ContextChangedError("Verified invoice context changed during classification")
            session.add(ReplyAnalysis(
                message_id=message_id, model=model[:100], result=analysis, input_fingerprint=fingerprint,
            ))
            targets = {item["invoice_no"] for item in analysis["invoices"]}
            event.payload = {**event.payload, "_resolved_ids": [
                row.id for row in match.candidates if row.invoice_no in targets
            ]}
            event.stage_attempts = 0
            event.stage = "CLASSIFIED"
    else:
        logger.info("Reusing reply analysis for event %d", event_id)

    with Session(engine) as session, session.begin():
        event = _owned(session, event_id, token)
        if event is None:
            return
        message, match = _store_email(session, event, lock_invoices=True)
        stored = session.scalar(select(ReplyAnalysis).where(ReplyAnalysis.message_id == message_id))
        if not message or not match or not stored or (
            _fingerprint(_classifier_input(message, match), match.automatic) != stored.input_fingerprint
        ):
            raise ContextChangedError("Verified invoice context changed before applying reply")
        _apply(session, message, match, stored.result)
        _complete(event, datetime.now(UTC))


def tick() -> None:
    """Process one due webhook. Network requests run outside queue transactions."""
    engine = get_engine()
    with Session(engine) as session, session.begin():
        now = datetime.now(UTC)
        event = _claim(session, now)
        if event is None:
            return
        event_id, token, email_id = event.id, event.claim_token, event.payload.get("email_id")
        if not isinstance(email_id, str) or not email_id:
            _fail(session, event, ReceivingError("Missing inbound email identifier", retryable=False), now)
            return
        retrieve = event.provider != "simulation" and not session.scalar(select(
            select(EmailMessage.id).where(
                EmailMessage.provider == event.provider,
                EmailMessage.provider_message_id == email_id,
            ).exists()
        ))
        logger.info("Reply event %d claimed at stage %s, queue age %.0f ms",
                    event_id, event.stage, (now - event.received_at).total_seconds() * 1000)
    stop = Event()
    renewal = Thread(target=_renew, args=(engine, stop, event_id, token), daemon=True)
    renewal.start()
    try:
        _process(engine, event_id, token, email_id, retrieve)
    except (ReceivingError, ClassificationError, ValueError, SQLAlchemyError) as exc:
        with Session(engine) as session, session.begin():
            event = _owned(session, event_id, token)
            if event is not None:
                _fail(session, event, exc, datetime.now(UTC))
    finally:
        stop.set()
        renewal.join()
