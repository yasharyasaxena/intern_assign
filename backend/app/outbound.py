"""Schedule reminders and deliver them through the durable PostgreSQL outbox."""

import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db import get_engine
from app.models import (
    ActivityLog, AutomationSettings, Customer, EmailMessage, FollowupCycle, InboundEvent,
    Invoice, InvoiceStatus, MessageInvoice, OutboundJob, ReviewTask,
)
from app.playbook import Playbook

LOG = logging.getLogger(__name__)
LEASE = timedelta(seconds=90)
RETRY_WINDOW = timedelta(hours=23)
MAX_ATTEMPTS = 6
ADDRESS = re.compile(r"[^@\s<>,]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")


@dataclass(frozen=True)
class DeliveryConfig:
    sender: str
    inbound_domain: str
    api_key: str
    inboxes: dict[str, str]
    daily_limit: int
    requests_per_second: int
    playbook: Playbook


@dataclass(frozen=True)
class Dispatch:
    job_id: int
    invoice_id: int
    attempt: int
    idempotency_key: str
    payload: dict


class DeliveryError(Exception):
    def __init__(self, message: str, retryable: bool, retry_after: int = 0):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _address(value: str) -> re.Match[str] | None:
    return ADDRESS.fullmatch(value) if len(value) <= 254 else None


def get_inbox_map() -> dict[str, str]:
    try:
        inboxes = json.loads(os.environ.get("TEST_INBOX_MAP", "{}"))
    except ValueError as error:
        raise ValueError("TEST_INBOX_MAP must contain a JSON object.") from error
    if not isinstance(inboxes, dict):
        raise ValueError("TEST_INBOX_MAP must contain a JSON object.")
    for name, value in inboxes.items():
        match = _address(value) if isinstance(value, str) else None
        if not name.strip() or not match:
            raise ValueError("Every inbox mapping needs a customer name and email address.")
        domain = match[1].lower()
        if domain in {"example.com", "example.net", "example.org"} or domain.endswith(
            (".example", ".invalid", ".test", ".localhost")
        ):
            raise ValueError("Inbox mappings must use controlled, routable addresses.")
    return inboxes


def _positive_env(name: str, default: int, maximum: int = 2_147_483_647) -> int:
    try:
        value = int(os.environ.get(name, default))
    except ValueError as error:
        raise ValueError(f"{name} must be a positive integer.") from error
    if not 1 <= value <= maximum:
        raise ValueError(f"{name} must be between 1 and {maximum}.")
    return value


def _config() -> DeliveryConfig:
    if os.environ.get("EMAIL_MODE", "disabled").lower() != "resend":
        raise ValueError("Set EMAIL_MODE=resend to enable live delivery.")
    sender = os.environ.get("EMAIL_FROM", "")
    inbound = os.environ.get("INBOUND_DOMAIN", "")
    key = os.environ.get("RESEND_API_KEY", "")
    if any(char in sender for char in "\r\n") or not _address(parseaddr(sender)[1]):
        raise ValueError("Set EMAIL_FROM to a verified sender address.")
    if not _address(f"test@{inbound}"):
        raise ValueError("Set INBOUND_DOMAIN to the Resend receiving domain.")
    if not key.strip():
        raise ValueError("Set RESEND_API_KEY before enabling delivery.")
    return DeliveryConfig(
        sender, inbound, key, get_inbox_map(),
        _positive_env("EMAIL_DAILY_LIMIT", 100),
        _positive_env("EMAIL_REQUESTS_PER_SECOND", 2, 20),
        _configured_playbook(),
    )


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
    missing = sorted(customer.name for customer in customers if customer.name not in config.inboxes)
    if missing:
        raise ValueError("Missing controlled inbox mappings for " + ", ".join(missing) + ".")


def validate_configuration(session: Session | None = None) -> dict:
    if session is None:
        with Session(get_engine()) as owned_session:
            return validate_configuration(owned_session)
    config = _config()
    customers = list(session.scalars(sa.select(Customer)))
    _validate_customers(customers, config)
    ready = session.scalar(sa.select(sa.func.count()).select_from(Invoice).where(
        Invoice.status == InvoiceStatus.READY,
    )) or 0
    projected = ready * len(config.playbook.steps)
    capacity = _remaining_capacity(session, config.daily_limit, datetime.now(UTC))
    return {
        "valid": True, "mode": "resend", "customer_count": len(customers),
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


def _new_cycle(session: Session, invoice: Invoice, now: datetime, playbook: Playbook) -> None:
    invoice.status = InvoiceStatus.CHASING
    invoice.chase_cycle += 1
    invoice.current_step = 0
    invoice.chasing_started_at = now
    invoice.next_action_at = now
    invoice.reply_token = invoice.reply_token or uuid4().hex
    session.add(FollowupCycle(
        invoice_id=invoice.id, cycle_number=invoice.chase_cycle,
        started_at=now, playbook_snapshot=playbook.snapshot(),
    ))


def start_campaign(session: Session, now: datetime) -> int:
    config = _config()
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
        _new_cycle(session, invoice, now, config.playbook)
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


def _configured_playbook() -> Playbook:
    return Playbook.load(
        Path(os.environ.get("PLAYBOOK_PATH", "/data/playbook.json")),
        _positive_env("PLAYBOOK_DAY_SECONDS", 86400),
        _positive_env("FINAL_GRACE_DAYS", 1),
    )


def resume_invoice(session: Session, invoice: Invoice, now: datetime) -> None:
    cycle = _cycle(session, invoice)
    if not cycle:
        _new_cycle(session, invoice, now, _configured_playbook())
        return
    snapshot = cycle.playbook_snapshot
    plan = Playbook.from_snapshot(snapshot) if snapshot else _configured_playbook()
    if invoice.current_step >= len(plan.steps) or cycle.ended_at:
        cycle.ended_at = cycle.ended_at or now
        _new_cycle(session, invoice, now, plan)
        return
    invoice.status = InvoiceStatus.CHASING
    invoice.next_action_at = now + timedelta(seconds=plan.gap_after(invoice.current_step))
    day_offset = plan.steps[invoice.current_step - 1].day if invoice.current_step else 0
    anchor = now - timedelta(seconds=day_offset * plan.day_seconds)
    cycle.playbook_snapshot = {**plan.snapshot(), "schedule_origin": anchor.isoformat()}


def _paused(session: Session) -> bool:
    return bool(session.scalar(sa.select(AutomationSettings.paused).where(AutomationSettings.id == 1)))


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
        InboundEvent.received_at >= now - timedelta(minutes=15),
        sa.or_(linked, recipient.contains([address]), recipient.astext == address),
    ))))


def _make_job(
    session: Session, invoice: Invoice, config: DeliveryConfig, plan: Playbook, now: datetime,
) -> OutboundJob | None:
    customer = session.get(Customer, invoice.customer_id)
    recipient = config.inboxes.get(customer.name) if customer else None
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
                reason="No controlled inbox is configured for this customer.",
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
    if not customer or job.payload.get("to") != [config.inboxes.get(customer.name)]:
        _fail(session, invoice, job, "The queued recipient does not match the configured controlled inbox.")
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


def _provider_error_detail(error: HTTPError, api_key: str) -> str:
    try:
        body = error.read(4096).decode("utf-8", errors="replace")
    except (AttributeError, OSError):
        return ""
    try:
        response = json.loads(body)
    except ValueError:
        if re.fullmatch(r"error code:\s*1010", body.strip(), re.IGNORECASE):
            return " The gateway returned client rejection code 1010."
        media_type = (error.headers.get("Content-Type") or "").partition(";")[0].strip().lower()
        if media_type == "text/html" or body.lstrip().startswith(("<!DOCTYPE", "<html")):
            return " The response was an HTML error page rather than a Resend API error."
        return ""
    if not isinstance(response, dict):
        return ""
    name = response.get("name") or response.get("code")
    message = response.get("message")
    details = []
    if isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,60}", name):
        details.append(name)
    if isinstance(message, str):
        clean = message.replace(api_key, "[redacted]") if api_key else message
        clean = re.sub(r"[\w.+%-]+@[\w.-]+\.[\w-]+", "[email]", clean)
        clean = re.sub(r"(?:re_|whsec_)[A-Za-z0-9_+/=-]+", "[redacted]", clean)
        clean = " ".join(clean.split())[:280]
        if clean:
            details.append(clean)
    return " " + " — ".join(details) if details else ""


def _send(config: DeliveryConfig, dispatch: Dispatch) -> str:
    request = Request(
        "https://api.resend.com/emails", method="POST",
        data=json.dumps(dispatch.payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {config.api_key}", "Content-Type": "application/json",
            "Idempotency-Key": dispatch.idempotency_key,
            "Accept": "application/json", "User-Agent": "followup-agent/1.0",
        },
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=12) as response:
            provider_id = json.load(response).get("id")
    except HTTPError as error:
        try:
            try:
                retry_after = int(error.headers.get("Retry-After", "0"))
            except ValueError:
                retry_after = 0
            detail = _provider_error_detail(error, config.api_key)
        finally:
            error.close()
        raise DeliveryError(
            f"Email provider returned HTTP {error.code}.{detail}",
            error.code in {408, 409, 429} or 500 <= error.code < 600,
            retry_after,
        ) from None
    except (AttributeError, URLError, TimeoutError, ValueError):
        raise DeliveryError("The email provider response could not be confirmed.", True) from None
    if not isinstance(provider_id, str) or not provider_id or len(provider_id) > 255:
        raise DeliveryError("The email provider did not return a message ID.", True)
    return provider_id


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
        reason=f"Email provider accepted playbook step {job.step}.",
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
        config = _config()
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
