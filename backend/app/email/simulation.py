"""Non-delivering transport for the isolated dashboard simulator."""

import os
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import DeliveryConfig, configured_playbook
from app.core.database import get_engine
from app.email.outbound.jobs import _claim, _finish
from app.models import Customer, EmailMessage, Invoice, InvoiceStatus, OutboundJob

DOMAIN = "simulation.invalid"


def enabled() -> bool:
    return (os.getenv("INBOX_SIMULATION") == "1"
            and os.getenv("EMAIL_MODE", "disabled").lower() == "disabled")


def require_simulation(session: Session) -> None:
    if not enabled() or session.scalar(select(func.current_database())) != "followup_simulation":
        raise ValueError("Use INBOX_SIMULATION=1, EMAIL_MODE=disabled and database followup_simulation.")


def inboxes(session: Session) -> dict[str, str]:
    return {row.name: f"customer-{row.id}@{DOMAIN}" for row in session.scalars(select(Customer))}


def configuration(session: Session) -> DeliveryConfig:
    require_simulation(session)
    return DeliveryConfig(f"accounts@{DOMAIN}", DOMAIN, "", inboxes(session),
                          10000, 1, configured_playbook())


def deliver(session: Session, invoice: Invoice, config: DeliveryConfig, now: datetime) -> None:
    # Claim and finish under one row lock. No network request or recoverable lease.
    dispatch = _claim(session, invoice.id, config, now)
    if dispatch:
        job = session.get(OutboundJob, dispatch.job_id)
        message = session.get(EmailMessage, job.message_id)
        message.provider = "simulation"
        message.message_id = f"<reminder-{job.id}@{DOMAIN}>"
        _finish(session, dispatch, config.playbook, now, f"reminder-{job.id}", None)


def tick() -> None:
    with Session(get_engine()) as session, session.begin():
        config = configuration(session)
        now = datetime.now(UTC)
        for invoice in session.scalars(select(Invoice).where(
            Invoice.status == InvoiceStatus.CHASING, Invoice.next_action_at <= now,
        ).order_by(Invoice.id).with_for_update(skip_locked=True)):
            deliver(session, invoice, config, now)
