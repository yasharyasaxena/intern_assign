"""Durably receive and process signed Resend email events."""

import base64
import binascii
import hmac
import json
import os
import re
import time
from datetime import UTC, datetime, timedelta, timezone
from email.utils import parseaddr
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request as ProviderRequest
from urllib.request import urlopen

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.classifier import ClassificationError, classify_reply
from app.db import get_engine
from app.models import (
    ActivityLog,
    Customer,
    EmailMessage,
    InboundEvent,
    Invoice,
    InvoiceStatus,
    MessageInvoice,
    ReplyAnalysis,
)

router = APIRouter()
MAX_WEBHOOK_BYTES = 256 * 1024
MAX_ATTEMPTS = 5
INDIA = timezone(timedelta(hours=5, minutes=30))
INVOICE_NO = re.compile(r"\bINV-\d+\b", re.IGNORECASE)
GROUP = re.compile(r"\ball\s+(?:(two|three|2|3)|(?:open\s+)?invoices)\b", re.IGNORECASE)
QUOTED = re.compile(
    r"^\s*(?:On .+ wrote:|[- ]*Original Message[- ]*|From:.+|--\s*)$", re.IGNORECASE
)
THREAD_ID = re.compile(r"<[^<>\s]+>")


class ReceivingError(RuntimeError):
    pass


def verify_signature(
    body: bytes,
    event_id: str,
    timestamp: str,
    signatures: str,
    secret: str,
    now: float,
) -> bool:
    """Verify the raw payload against Resend's Svix headers."""
    if not event_id or len(event_id) > 255 or not secret.startswith("whsec_"):
        return False
    try:
        seconds = int(timestamp)
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
    except (ValueError, binascii.Error):
        return False
    if not key or abs(now - seconds) > 300:
        return False
    content = f"{event_id}.{timestamp}.".encode() + body
    expected = base64.b64encode(hmac.digest(key, content, "sha256"))
    return any(
        hmac.compare_digest(expected, item[3:].encode())
        for item in signatures.split()
        if item.startswith("v1,")
    )


def _persist_webhook(event_id: str, data: dict) -> None:
    with Session(get_engine()) as session, session.begin():
        session.execute(
            insert(InboundEvent)
            .values(provider="resend", provider_event_id=event_id, payload=data)
            .on_conflict_do_nothing(index_elements=["provider", "provider_event_id"])
        )


@router.post("/api/v1/webhooks/resend", status_code=202)
async def receive(request: Request) -> dict[str, bool]:
    secret = os.getenv("RESEND_WEBHOOK_SECRET")
    if not secret:
        raise HTTPException(503, "Resend webhook is not configured")
    chunks = bytearray()
    async for chunk in request.stream():
        if len(chunks) + len(chunk) > MAX_WEBHOOK_BYTES:
            raise HTTPException(413, "Webhook body too large")
        chunks.extend(chunk)
    body = bytes(chunks)
    event_id = request.headers.get("svix-id", "")
    if not verify_signature(
        body,
        event_id,
        request.headers.get("svix-timestamp", ""),
        request.headers.get("svix-signature", ""),
        secret,
        time.time(),
    ):
        raise HTTPException(401, "Invalid webhook signature")
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(400, "Invalid webhook JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Invalid webhook body")
    if payload.get("type") == "email.received":
        data = payload.get("data")
        email_id = data.get("email_id") if isinstance(data, dict) else None
        if not isinstance(email_id, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,255}", email_id
        ):
            raise HTTPException(400, "Missing receiving email identifier")
        await run_in_threadpool(_persist_webhook, event_id, data)
    return {"accepted": True}


class _VisibleHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ignored: list[str] = []
        self.chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"blockquote", "script", "style", "head"}:
            self.ignored.append(tag)
        if not self.ignored and tag in {"br", "p", "div", "li", "tr"}:
            self.chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self.ignored and tag == self.ignored[-1]:
            self.ignored.pop()

    def handle_data(self, data: str) -> None:
        if not self.ignored:
            self.chunks.append(data)


def clean_body(text: object, html: object) -> str:
    if not isinstance(text, str) or not text.strip():
        if not isinstance(html, str):
            return ""
        parser = _VisibleHTML()
        parser.feed(html[:200000])
        text = "".join(parser.chunks)
    lines = []
    for line in text[:100000].splitlines():
        if QUOTED.match(line):
            break
        if not line.lstrip().startswith(">"):
            lines.append(line)
    return "\n".join(lines).replace("\x00", "").strip()


def _retrieve(email_id: str) -> dict:
    key = os.getenv("RESEND_RECEIVING_API_KEY") or os.getenv("RESEND_API_KEY")
    if not key:
        raise ReceivingError("Resend receiving API key is not configured")
    request = ProviderRequest(
        f"https://api.resend.com/emails/receiving/{quote(email_id, safe='')}",
        headers={"Authorization": f"Bearer {key}", "User-Agent": "followup-agent/1.0"},
    )
    try:
        with urlopen(request, timeout=12) as response:
            data = json.loads(response.read(8 * 1024 * 1024))
    except HTTPError as exc:
        raise ReceivingError(
            f"Resend receiving request failed with HTTP {exc.code}"
        ) from exc
    except (URLError, TimeoutError, ValueError) as exc:
        raise ReceivingError(
            "Resend receiving request did not return valid email data"
        ) from exc
    if not isinstance(data, dict):
        raise ReceivingError("Resend returned invalid email data")
    return data


def _address(value: object) -> str:
    return parseaddr(value)[1].lower() if isinstance(value, str) else ""


def _recipients(email: dict, webhook: dict) -> list[str]:
    addresses: set[str] = set()
    for source, fields in ((email, ("to", "received_for")), (webhook, ("to",))):
        for field in fields:
            values = source.get(field)
            if isinstance(values, list):
                addresses.update(filter(None, map(_address, values)))
    return sorted(addresses)


def _headers(email: dict) -> dict[str, str]:
    values = email.get("headers")
    if not isinstance(values, dict):
        return {}
    return {
        name.lower(): value for name, value in values.items() if isinstance(value, str)
    }


def _safe_match(
    session: Session,
    sender: str,
    recipients: list[str],
    headers: dict[str, str],
    subject: str,
    body: str,
) -> tuple[list[Invoice], str]:
    from app.outbound import get_inbox_map

    address_map = get_inbox_map()
    expected_customers = {
        name for name, address in address_map.items() if sender == _address(address)
    }
    if not expected_customers or not sender:
        return [], "Sender does not match a configured customer inbox"
    domain = os.getenv("INBOUND_DOMAIN", "").strip().lower()
    local_parts = [
        recipient.partition("@")[0]
        for recipient in recipients
        if domain and recipient.partition("@")[2] == domain
    ]
    if not local_parts:
        return [], "Message did not target the configured inbound domain"
    tokens = {
        part.removeprefix("invoice-")
        for part in local_parts
        if part.startswith("invoice-")
    }
    token_matches = list(
        session.scalars(select(Invoice).where(Invoice.reply_token.in_(tokens)))
    )
    references = set(THREAD_ID.findall(headers.get("in-reply-to", "")))
    references.update(THREAD_ID.findall(headers.get("references", "")))
    related_invoices = {invoice.id: invoice for invoice in token_matches}
    if references:
        for invoice in session.scalars(
            select(Invoice)
            .join(MessageInvoice, MessageInvoice.invoice_id == Invoice.id)
            .join(EmailMessage, EmailMessage.id == MessageInvoice.message_id)
            .where(
                EmailMessage.direction == "OUTBOUND",
                EmailMessage.message_id.in_(references),
            )
        ):
            related_invoices[invoice.id] = invoice
    body_numbers = {number.upper() for number in INVOICE_NO.findall(body)}
    explicit = body_numbers or (
        {number.upper() for number in INVOICE_NO.findall(subject)}
        if not related_invoices
        else set()
    )
    mentioned = list(
        session.scalars(select(Invoice).where(Invoice.invoice_no.in_(explicit)))
    )
    if len(mentioned) != len(explicit):
        return [], "Reply includes an unknown invoice number"
    owners = {
        invoice.customer_id for invoice in (*related_invoices.values(), *mentioned)
    }
    if len(owners) > 1:
        return [], "Reply references invoices from different customers"
    customer_query = select(Customer).where(Customer.name.in_(expected_customers))
    if owners:
        customer_query = customer_query.where(Customer.id.in_(owners))
    customers = list(session.scalars(customer_query))
    if len(customers) != 1:
        return [], "Customer could not be identified safely"
    targets = mentioned or list(related_invoices.values())
    eligible = list(
        session.scalars(
            select(Invoice)
            .where(
                Invoice.customer_id == customers[0].id,
                Invoice.status.not_in(
                    [InvoiceStatus.READY, InvoiceStatus.PAID, InvoiceStatus.CLOSED]
                ),
            )
            .order_by(Invoice.invoice_no)
        )
    )
    group_mention = None if explicit else GROUP.search(body[:1000])
    if group_mention:
        group_count = {"2": 2, "3": 3, "two": 2, "three": 3}.get(
            (group_mention.group(1) or "").lower()
        )
        if group_count is not None and len(eligible) != group_count:
            return [], "Reply group size does not match the customer's active invoices"
        targets = eligible
    if not targets:
        targets = eligible if len(eligible) == 1 else []
    if not targets:
        return [], "Reply does not identify an invoice"
    return sorted(targets, key=lambda invoice: invoice.id), ""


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
    from app.lifecycle import apply_reply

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
