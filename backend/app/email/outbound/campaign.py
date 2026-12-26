import sqlalchemy as sa
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import DeliveryConfig, configured_playbook, delivery_config
from app.core.database import get_engine
from app.email.outbound.playbook import Playbook
from app.models import (
    ActivityLog,
    AutomationSettings,
    Customer,
    FollowupCycle,
    Invoice,
    InvoiceStatus,
    OutboundJob,
)


LEASE = timedelta(seconds=90)
def _midnight(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def _remaining_capacity(session: Session, limit: int, now: datetime) -> int:
    used = session.scalar(
        sa.select(sa.func.count()).select_from(OutboundJob).where(
            sa.or_(
                OutboundJob.sent_at >= _midnight(now),
                sa.and_(
                    OutboundJob.status == "SENDING",
                    OutboundJob.claimed_at >= now - LEASE,
                    OutboundJob.claimed_at >= _midnight(now),
                ),
            )
        )
    ) or 0
    return max(limit - used, 0)


def _validate_customers(customers: list[Customer], config: DeliveryConfig) -> None:
    missing = sorted(c.name for c in customers if not config.recipient(c.name, c.contact_email))
    if missing:
        reason = "Missing controlled inbox mappings" if config.inboxes else "Invalid or placeholder contact_email"
        raise ValueError(reason + " for " + ", ".join(missing) + ".")


def validate_configuration(session: Session | None = None) -> dict:
    if session is None:
        with Session(get_engine()) as owned_session:
            return validate_configuration(owned_session)
    config = delivery_config()
    customers = list(session.scalars(sa.select(Customer)))
    _validate_customers(customers, config)
    ready = session.scalar(sa.select(sa.func.count()).select_from(Invoice).where(
        Invoice.status == InvoiceStatus.READY,
    )) or 0
    projected = ready * len(config.playbook.steps)
    capacity = _remaining_capacity(session, config.daily_limit, datetime.now(UTC))
    return {
        "valid": True, "mode": "resend", "customer_count": len(customers),
        "recipient_source": config.recipient_source,
        "ready_count": ready, "projected_emails": projected,
        "remaining_daily_capacity": capacity,
        "capacity_warning": (
            "The full sequence may span multiple days under the configured daily send limit."
            if projected > capacity else None
        ),
    }


def _automation_settings(session: Session) -> AutomationSettings:
    session.execute(insert(AutomationSettings).values(id=1).on_conflict_do_nothing())
    return session.scalars(
        sa.select(AutomationSettings).where(AutomationSettings.id == 1).with_for_update()
    ).one()


def set_paused(session: Session, paused: bool) -> None:
    settings = _automation_settings(session)
    if settings.paused != paused:
        settings.paused = paused
        session.add(ActivityLog(
            event_type="AUTOMATION_PAUSED" if paused else "AUTOMATION_RESUMED",
            reason="Outbound automation updated by reviewer.",
        ))


def _new_cycle(
    session: Session, invoice: Invoice, now: datetime, playbook: Playbook,
    *, recipient_source: str = "test",
) -> None:
    invoice.status = InvoiceStatus.CHASING
    invoice.chase_cycle += 1
    invoice.current_step = 0
    invoice.chasing_started_at = now
    invoice.next_action_at = now
    invoice.reply_token = invoice.reply_token or uuid4().hex
    session.add(FollowupCycle(
        invoice_id=invoice.id, cycle_number=invoice.chase_cycle,
        started_at=now, playbook_snapshot={**playbook.snapshot(), "recipient_source": recipient_source},
    ))


def start_campaign(session: Session, now: datetime) -> int:
    config = delivery_config()
    settings = _automation_settings(session)
    _validate_customers(list(session.scalars(sa.select(Customer))), config)
    invoices = list(session.scalars(
        sa.select(Invoice).where(Invoice.status == InvoiceStatus.READY)
        .order_by(Invoice.id).with_for_update()
    ))
    if len(invoices) > _remaining_capacity(session, config.daily_limit, now):
        raise ValueError("The initial campaign exceeds the configured remaining daily email capacity.")
    if invoices:
        settings.paused = False
    for invoice in invoices:
        _new_cycle(session, invoice, now, config.playbook, recipient_source=config.recipient_source)
        session.add(ActivityLog(
            invoice_id=invoice.id, event_type="CHASING_STARTED",
            reason="Campaign started for the imported invoice.",
        ))
    return len(invoices)


def _cycle(session: Session, invoice: Invoice) -> FollowupCycle | None:
    return session.scalar(sa.select(FollowupCycle).where(
        FollowupCycle.invoice_id == invoice.id, FollowupCycle.cycle_number == invoice.chase_cycle,
    ))


def _cycle_plan(cycle: FollowupCycle, fallback: Playbook) -> Playbook:
    if cycle.playbook_snapshot:
        return Playbook.from_snapshot(cycle.playbook_snapshot)
    cycle.playbook_snapshot = fallback.snapshot()
    return fallback


def resume_invoice(session: Session, invoice: Invoice, now: datetime) -> None:
    cycle = _cycle(session, invoice)
    if not cycle:
        _new_cycle(session, invoice, now, configured_playbook())
        return
    snapshot = cycle.playbook_snapshot
    plan = Playbook.from_snapshot(snapshot) if snapshot else configured_playbook()
    if invoice.current_step >= len(plan.steps) or cycle.ended_at:
        cycle.ended_at = cycle.ended_at or now
        _new_cycle(session, invoice, now, plan, recipient_source=(snapshot or {}).get("recipient_source", "test"))
        return
    invoice.status = InvoiceStatus.CHASING
    invoice.next_action_at = now + timedelta(seconds=plan.gap_after(invoice.current_step))
    day_offset = plan.steps[invoice.current_step - 1].day if invoice.current_step else 0
    anchor = now - timedelta(seconds=day_offset * plan.day_seconds)
    cycle.playbook_snapshot = {**(snapshot or plan.snapshot()), "schedule_origin": anchor.isoformat()}


def _paused(session: Session) -> bool:
    return bool(session.scalar(sa.select(AutomationSettings.paused).where(AutomationSettings.id == 1)))
