import os
import re
from email.utils import parseaddr
from html.parser import HTMLParser

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Customer, EmailMessage, Invoice, InvoiceStatus, MessageInvoice


INVOICE_NO = re.compile(r"\bINV-\d+\b", re.IGNORECASE)
GROUP = re.compile(r"\ball\s+(?:(two|three|2|3)|(?:open\s+)?invoices)\b", re.IGNORECASE)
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
    from app.core.config import get_inbox_map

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
