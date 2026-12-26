import logging
import os
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.core.database import get_engine
from app.models import (
    ActivityLog,
    Customer,
    EmailMessage,
    FollowupCycle,
    InboundEvent,
    Invoice,
    InvoiceStatus,
    MessageInvoice,
    OutboundJob,
    ReviewTask,
)
from app.email.outbound.playbook import Playbook

from app.core.config import DeliveryConfig, delivery_config
from app.email.outbound.campaign import (
    LEASE,
    _midnight,
    _remaining_capacity,
    _cycle,
    _cycle_plan,
    _paused,
)
from app.email.outbound.delivery import Dispatch, DeliveryError, _send


LOG = logging.getLogger(__name__)
RETRY_WINDOW = timedelta(hours=23)
MAX_ATTEMPTS = 6


def _escalate(session: Session, invoice: Invoice, cycle: FollowupCycle, now: datetime) -> None:
    reply_id = session.scalar(
        sa.select(EmailMessage.id).where(
            MessageInvoice.invoice_id == invoice.id,
            MessageInvoice.message_id == EmailMessage.id,
            EmailMessage.direction == "INBOUND",
            EmailMessage.occurred_at >= cycle.started_at,
        ).order_by(EmailMessage.occurred_at.desc(), EmailMessage.id.desc()).limit(1)
    )
    invoice.status = InvoiceStatus.NO_ACTIONABLE_REPLY if reply_id else InvoiceStatus.NO_REPLY
    invoice.next_action_at = None
    cycle.ended_at = now
    reason = (
        "The follow-up sequence finished without an actionable reply."
        if reply_id else "No reply arrived before the final follow-up grace period ended."
    )
    session.add_all([
        ReviewTask(invoice_id=invoice.id, kind=invoice.status.value, reason=reason, source_message_id=reply_id),
        ActivityLog(invoice_id=invoice.id, event_type=invoice.status.value, reason=reason),
    ])


def _reply_pending(
    session: Session, invoice: Invoice, config: DeliveryConfig, now: datetime,
) -> bool:
    linked = sa.exists().where(
        EmailMessage.inbound_event_id == InboundEvent.id,
        MessageInvoice.message_id == EmailMessage.id,
        MessageInvoice.invoice_id == invoice.id,
    )
    recipient = InboundEvent.payload["to"]
    address = f"invoice-{invoice.reply_token}@{config.inbound_domain}"
    return bool(session.scalar(sa.select(sa.exists().where(
        InboundEvent.processed_at.is_(None),
        sa.or_(
            _verified_reply_scope(invoice),
            sa.and_(
                InboundEvent.verified_customer_id.is_(None),
                InboundEvent.received_at >= now - timedelta(minutes=15),
                sa.or_(linked, recipient.contains([address]), recipient.astext == address),
            ),
        ),
    ))))


def _verified_reply_scope(invoice: Invoice):
    return sa.and_(
        InboundEvent.verified_customer_id == invoice.customer_id,
        sa.func.coalesce(
            InboundEvent.payload["_resolved_ids"],
            InboundEvent.payload["_verified_match"]["ids"],
        ).op("@>")(sa.cast([invoice.id], InboundEvent.payload.type)),
    )


def verified_reply_pending(session: Session, invoice: Invoice) -> bool:
    return bool(session.scalar(sa.select(sa.exists().where(
        InboundEvent.processed_at.is_(None), _verified_reply_scope(invoice),
    ))))


def _make_job(
    session: Session, invoice: Invoice, config: DeliveryConfig, plan: Playbook, now: datetime,
) -> OutboundJob | None:
    customer = session.get(Customer, invoice.customer_id)
    recipient = config.recipient(customer.name, customer.contact_email) if customer else None
    if not recipient or not customer:
        return None
    invoice.reply_token = invoice.reply_token or uuid4().hex
    step = plan.steps[invoice.current_step]
    fields = {
        "invoice_no": invoice.invoice_no, "contact_name": customer.contact_name,
        "amount_inr": format(invoice.amount_inr - invoice.paid_amount_inr, ".2f"),
        "due_date": invoice.due_date.isoformat(),
    }
    payload = {
        "from": config.sender, "to": [recipient],
        "reply_to": [f"invoice-{invoice.reply_token}@{config.inbound_domain}"],
        "subject": step.subject.format_map(fields), "text": step.body.format_map(fields),
    }
    if any(char in payload["subject"] for char in ("\r", "\n")):
        raise ValueError("Rendered email subject contains a line break.")
    message = EmailMessage(
        customer_id=customer.id, direction="OUTBOUND", provider="resend",
        sender=config.sender, recipients=[recipient], subject=payload["subject"], body=payload["text"],
        occurred_at=now,
    )
    session.add(message)
    session.flush()
    session.add(MessageInvoice(invoice_id=invoice.id, message_id=message.id))
    job = OutboundJob(
        invoice_id=invoice.id, message_id=message.id, chase_cycle=invoice.chase_cycle,
        step=step.step, idempotency_key=f"followup:{invoice.reply_token}:{invoice.chase_cycle}:{step.step}",
        payload=payload, available_at=now, created_at=now,
    )
    session.add(job)
    session.flush()
    return job


def _fail(session: Session, invoice: Invoice, job: OutboundJob, error: str) -> None:
    job.status = "FAILED"
    job.last_error = error
    if invoice.chase_cycle == job.chase_cycle and invoice.status == InvoiceStatus.CHASING:
        invoice.next_action_at = None
    session.add(ActivityLog(
        invoice_id=invoice.id, message_id=job.message_id, event_type="EMAIL_FAILED",
        reason=error, details={"job_id": job.id, "step": job.step},
    ))


def _claim(
    session: Session, invoice_id: int, config: DeliveryConfig, now: datetime,
) -> Dispatch | None:
    if _paused(session):
        return None
    invoice = session.scalar(
        sa.select(Invoice).where(Invoice.id == invoice_id).with_for_update(skip_locked=True)
    )
    if not invoice or invoice.status != InvoiceStatus.CHASING:
        return None
    if not invoice.next_action_at or invoice.next_action_at > now:
        return None
    if invoice.paid_amount_inr >= invoice.amount_inr:
        invoice.next_action_at = None
        return None
    cycle = _cycle(session, invoice)
    if not cycle or cycle.ended_at:
        return None
    plan = _cycle_plan(cycle, config.playbook)
    if _reply_pending(session, invoice, config, now):
        invoice.next_action_at = now + timedelta(seconds=5)
        return None
    if invoice.current_step >= len(plan.steps):
        _escalate(session, invoice, cycle, now)
        return None
    # Cycles created before CSV delivery was supported always used test inboxes.
    if cycle.playbook_snapshot.get("recipient_source", "test") != config.recipient_source:
        invoice.next_action_at = now + timedelta(minutes=5)
        LOG.warning("Recipient settings changed for invoice %s. Restore the original delivery mode.", invoice.id)
        return None
    if not _remaining_capacity(session, config.daily_limit, now):
        invoice.next_action_at = _midnight(now) + timedelta(days=1)
        return None
    step = invoice.current_step + 1
    job = session.scalar(sa.select(OutboundJob).where(
        OutboundJob.invoice_id == invoice.id, OutboundJob.chase_cycle == invoice.chase_cycle,
        OutboundJob.step == step,
    ))
    if job is None:
        job = _make_job(session, invoice, config, plan, now)
        if job is None:
            invoice.next_action_at = None
            session.add(ActivityLog(
                invoice_id=invoice.id, event_type="EMAIL_FAILED",
                reason="No valid recipient is configured for this customer.",
            ))
            return None
    if job.status not in {"PENDING", "SENDING"}:
        invoice.next_action_at = None
        return None
    if job.available_at > now:
        invoice.next_action_at = job.available_at
        return None
    if job.status == "SENDING" and job.claimed_at and job.claimed_at > now - LEASE:
        invoice.next_action_at = job.claimed_at + LEASE
        return None
    customer = session.get(Customer, invoice.customer_id)
    recipient = config.recipient(customer.name, customer.contact_email) if customer else None
    if not recipient or job.payload.get("to") != [recipient]:
        _fail(session, invoice, job, "The queued recipient does not match the current recipient.")
        return None
    if job.attempts and (job.created_at <= now - RETRY_WINDOW or job.attempts >= MAX_ATTEMPTS):
        _fail(session, invoice, job, "Email delivery could not be confirmed within the safe retry window.")
        return None
    job.status = "SENDING"
    job.attempts += 1
    job.claimed_at = now
    invoice.next_action_at = now + LEASE
    return Dispatch(job.id, invoice.id, job.attempts, job.idempotency_key, job.payload)


def _eligible(session: Session, dispatch: Dispatch, config: DeliveryConfig, now: datetime) -> bool:
    invoice = session.scalar(
        sa.select(Invoice).where(Invoice.id == dispatch.invoice_id).with_for_update()
    )
    job = session.get(OutboundJob, dispatch.job_id)
    if not invoice or not job or job.status != "SENDING" or job.attempts != dispatch.attempt:
        return False
    pending_reply = _reply_pending(session, invoice, config, now)
    if (
        _paused(session) or invoice.status != InvoiceStatus.CHASING
        or invoice.chase_cycle != job.chase_cycle or invoice.paid_amount_inr >= invoice.amount_inr
        or pending_reply
    ):
        job.status = "PENDING"
        job.attempts -= 1
        job.claimed_at = None
        if invoice.status == InvoiceStatus.CHASING and invoice.chase_cycle == job.chase_cycle:
            invoice.next_action_at = now + timedelta(seconds=5 if pending_reply else 0)
        return False
    return True


def _finish(
    session: Session, dispatch: Dispatch, plan: Playbook, now: datetime,
    provider_id: str | None, error: DeliveryError | None,
) -> None:
    invoice = session.scalars(sa.select(Invoice).where(
        Invoice.id == dispatch.invoice_id,
    ).with_for_update()).one()
    job = session.get(OutboundJob, dispatch.job_id)
    if not job or job.status != "SENDING" or job.attempts != dispatch.attempt:
        return
    if error:
        job.last_error = str(error)
        if error.retryable and job.attempts < MAX_ATTEMPTS:
            delay = max(2 ** job.attempts, error.retry_after)
            job.available_at = now + timedelta(seconds=delay)
            job.status = "PENDING"
            if invoice.status == InvoiceStatus.CHASING and invoice.chase_cycle == job.chase_cycle:
                invoice.next_action_at = job.available_at
        else:
            _fail(session, invoice, job, str(error))
        return
    job.status = "SENT"
    job.sent_at = now
    job.last_error = None
    message = session.get(EmailMessage, job.message_id)
    if message:
        message.provider_message_id = provider_id
        message.occurred_at = now
    if invoice.chase_cycle == job.chase_cycle:
        invoice.current_step = max(invoice.current_step, job.step)
        if invoice.status == InvoiceStatus.CHASING:
            cycle = _cycle(session, invoice)
            if cycle:
                snapshot = _cycle_plan(cycle, plan)
                next_run = now + timedelta(seconds=snapshot.gap_after(job.step))
                if job.step < len(snapshot.steps):
                    origin = (cycle.playbook_snapshot or {}).get("schedule_origin")
                    anchor = datetime.fromisoformat(origin) if origin else cycle.started_at
                    scheduled = anchor + timedelta(
                        seconds=snapshot.steps[job.step].day * snapshot.day_seconds,
                    )
                    next_run = scheduled if scheduled > now else next_run
                invoice.next_action_at = next_run
    session.add(ActivityLog(
        invoice_id=invoice.id, message_id=job.message_id, event_type="EMAIL_SUBMITTED",
        reason=(f"Simulated playbook step {job.step}. No email sent."
                if message and message.provider == "simulation"
                else f"Email provider accepted playbook step {job.step}."),
        details={"job_id": job.id, "step": job.step},
    ))


def retry_job(session: Session, job_id: int, now: datetime) -> None:
    job = session.get(OutboundJob, job_id)
    if not job:
        raise ValueError("Outbound job not found.")
    invoice = session.scalars(
        sa.select(Invoice).where(Invoice.id == job.invoice_id).with_for_update()
    ).one()
    session.refresh(job)
    if job.status != "FAILED" or invoice.status != InvoiceStatus.CHASING:
        raise ValueError("Only a failed job for a chasing invoice can be retried.")
    if invoice.chase_cycle != job.chase_cycle or invoice.current_step + 1 != job.step:
        raise ValueError("This job no longer matches the active follow-up step.")
    if job.created_at <= now - RETRY_WINDOW:
        raise ValueError("The provider idempotency window expired. Verify delivery before sending again.")
    job.status = "PENDING"
    job.available_at = now
    # Allow one operator-initiated attempt within the original idempotency window.
    job.attempts = min(job.attempts, MAX_ATTEMPTS - 1)
    invoice.next_action_at = now
    session.add(ActivityLog(
        invoice_id=invoice.id, message_id=job.message_id, event_type="EMAIL_RETRY_REQUESTED",
        reason="A reviewer requested a retry of the failed email.",
        details={"job_id": job.id},
    ))


def tick() -> None:
    if os.environ.get("EMAIL_MODE", "disabled").lower() != "resend":
        return
    try:
        config = delivery_config()
    except ValueError as error:
        LOG.warning("Outbound automation disabled by configuration. %s", error)
        return
    engine = get_engine()
    with Session(engine) as session:
        if _paused(session):
            return
        due_ids = list(session.scalars(sa.select(Invoice.id).where(
            Invoice.status == InvoiceStatus.CHASING, Invoice.next_action_at <= datetime.now(UTC),
        ).order_by(Invoice.next_action_at, Invoice.id).limit(10)))
    last_request = 0.0
    for invoice_id in due_ids:
        wait = 1 / config.requests_per_second - (time.monotonic() - last_request)
        if wait > 0:
            time.sleep(wait)
        with Session(engine) as session, session.begin():
            dispatch = _claim(session, invoice_id, config, datetime.now(UTC))
        if not dispatch:
            continue
        with Session(engine) as session, session.begin():
            eligible = _eligible(session, dispatch, config, datetime.now(UTC))
        if not eligible:
            continue
        last_request = time.monotonic()
        error, provider_id = None, None
        try:
            provider_id = _send(config, dispatch)
        except DeliveryError as failure:
            error = failure
        with Session(engine) as session, session.begin():
            _finish(session, dispatch, config.playbook, datetime.now(UTC), provider_id, error)
        if error and error.retry_after:
            break
