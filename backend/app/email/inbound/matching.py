import os
from dataclasses import dataclass
import re
from email.utils import parseaddr
from html.parser import HTMLParser

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ai.references import mentions
from app.models import Customer, EmailMessage, FollowupCycle, Invoice, InvoiceStatus, MessageInvoice


QUOTED = re.compile(
    r"^\s*(?:On .+ wrote:|[- ]*Original Message[- ]*|From:.+|--\s*)$", re.IGNORECASE
)
THREAD_ID = re.compile(r"<[^<>\s]+>")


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
    return clean_body_with_limit(text, html)[0]


def clean_body_with_limit(text: object, html: object) -> tuple[str, bool]:
    truncated = False
    if not isinstance(text, str) or not text.strip():
        if not isinstance(html, str):
            return "", False
        truncated = len(html) > 200000
        parser = _VisibleHTML()
        parser.feed(html[:200000])
        text = "".join(parser.chunks)
    truncated = truncated or len(text) > 100000
    lines = []
    for line in text[:100000].splitlines():
        if QUOTED.match(line):
            break
        if not line.lstrip().startswith(">"):
            lines.append(line)
    return "\n".join(lines).replace("\x00", "").strip(), truncated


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


@dataclass
class Match:
    customer_id: int
    original: str | None
    candidates: list[Invoice]
    automatic: bool = False
    thread: tuple[str, ...] = ()

    def classifier_context(self) -> dict:
        return {
            "original_invoice": self.original,
            "thread_invoices": self.thread,
            "invoices": [{
                "invoice_no": row.invoice_no,
                "status": row.status.value,
                "invoice_date": row.invoice_date.isoformat(),
                "due_date": row.due_date.isoformat(),
                "outstanding": str(row.amount_inr - row.paid_amount_inr),
            } for row in self.candidates],
        }


def _safe_match(
    session: Session,
    sender: str,
    recipients: list[str],
    headers: dict[str, str],
    subject: str,
    body: str,
    *, inboxes: dict[str, str] | None = None, inbound_domain: str | None = None,
) -> tuple[Match | None, str]:
    from app.core.config import get_inbox_map, valid_recipient

    address_map = get_inbox_map() if inboxes is None else inboxes
    if address_map:
        names = [name for name, address in address_map.items() if sender == _address(address)]
        if not names:
            return None, "Sender does not match a configured customer inbox"
        customer_query = select(Customer).where(Customer.name.in_(names))
    else:
        if not valid_recipient(sender):
            return None, "Invalid customer sender address"
        customer_query = select(Customer).where(func.lower(Customer.contact_email) == sender.lower())
    domain = (inbound_domain or os.getenv("INBOUND_DOMAIN", "")).strip().lower()
    local_parts = [
        recipient.partition("@")[0]
        for recipient in recipients
        if domain and recipient.partition("@")[2] == domain
    ]
    if not local_parts:
        return None, "Message did not target the configured inbound domain"
    tokens = {
        part.removeprefix("invoice-")
        for part in local_parts
        if part.startswith("invoice-")
    }
    token_matches = list(
        session.scalars(select(Invoice).where(Invoice.reply_token.in_(tokens)))
    )
    if tokens != {row.reply_token for row in token_matches}:
        return None, "Unknown reply token"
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
    if len(related_invoices) > 1:
        return None, "Conflicting thread or token references"
    subject_ids = mentions(subject) if not related_invoices else set()
    explicit = mentions(body) | subject_ids
    mentioned = list(
        session.scalars(select(Invoice).where(Invoice.invoice_no.in_(explicit)))
    )
    if len(mentioned) != len(explicit):
        return None, "Reply includes an unknown invoice number"
    owners = {
        invoice.customer_id for invoice in (*related_invoices.values(), *mentioned)
    }
    if len(owners) > 1:
        return None, "Reply references invoices from different customers"
    if owners:
        customer_query = customer_query.where(Customer.id.in_(owners))
    customers = list(session.scalars(customer_query))
    if len(customers) != 1:
        return None, "Customer could not be identified safely"
    original = next(iter(related_invoices.values()), None)
    original_no = original.invoice_no if original else (
        next(iter(subject_ids)) if len(subject_ids) == 1 else None
    )
    customer_id = customers[0].id
    rows = session.execute(
        select(Invoice, FollowupCycle.id, FollowupCycle.playbook_snapshot["recipient_source"].astext)
        .outerjoin(FollowupCycle, (FollowupCycle.invoice_id == Invoice.id)
                   & (FollowupCycle.cycle_number == Invoice.chase_cycle))
        .where(Invoice.customer_id == customer_id)
        .order_by(Invoice.id)
    )
    source = "test" if address_map else "csv"
    active, history = [], []
    for row, cycle_id, cycle_source in rows:
        if cycle_id is not None and (cycle_source or "test") != source:
            if row.invoice_no in explicit or row.invoice_no == original_no:
                return None, "Reply targets an invoice from a different delivery mode"
            continue
        if row.status not in (InvoiceStatus.READY, InvoiceStatus.PAID, InvoiceStatus.CLOSED):
            active.append(row)
        elif row.invoice_no in explicit or row.invoice_no == original_no:
            history.append(row)
    if not active:
        return None, "No active invoice for this customer"
    if not original_no and len(active) == 1 and not history:
        original_no = active[0].invoice_no
    automatic = headers.get("auto-submitted", "no").lower().split(";")[0].strip() != "no"
    # A subject listing multiple verified invoices can establish group context
    # only when no stronger token or outbound thread has identified an invoice.
    thread = tuple(sorted(subject_ids)) if len(subject_ids) > 1 else ()
    return Match(customer_id, original_no, active + history, automatic, thread), ""
