"""Queue customer replies in the isolated dashboard database for the normal worker."""

import argparse
import hashlib
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.cli.evaluate_replies import FIXTURE_DIR, load_cases
from app.core.database import get_engine
from app.email import simulation
from app.email.outbound.campaign import _new_cycle
from app.models import ActivityLog, EmailMessage, InboundEvent, Invoice, InvoiceStatus, OutboundJob


def plan(args, imported: set[str]) -> tuple[set[str], list[tuple[str, str, str]]]:
    if args.scenario:
        replies = [
            ("INV-101", "Will pay tomorrow.", "promise"),
            ("INV-103", "I dispute INV-103. The amount is incorrect.", "dispute"),
            ("INV-104", "I already paid INV-104 via NEFT yesterday.", "claim"),
        ]
        if "INV-105" in imported:
            replies.append(("INV-105", "Thanks, received.", "acknowledgement"))
        return {"INV-102", *(number for number, _, _ in replies)}, replies
    if args.invoice:
        body = args.reply.strip()
        return {args.invoice}, [(args.invoice, body, hashlib.sha256(body.encode()).hexdigest())]
    folder = FIXTURE_DIR if FIXTURE_DIR.is_dir() else Path("/data")
    cases = load_cases(folder / "sample_replies.md", folder / "invoices.csv")
    selected = [case for case in cases if args.all_cases or case.number in args.case]
    targets = {row["invoice_no"] for case in selected for row in case.candidates}
    return targets, [(min(case.invoice_numbers), case.body, f"case-{case.number}") for case in selected]


def enqueue(session: Session, invoice: Invoice, body: str, key: str, now: datetime) -> bool:
    reminder = session.scalar(select(EmailMessage).join(
        OutboundJob, OutboundJob.message_id == EmailMessage.id
    ).where(
        OutboundJob.invoice_id == invoice.id, OutboundJob.status == "SENT",
        OutboundJob.chase_cycle == invoice.chase_cycle, EmailMessage.provider == "simulation",
    ).order_by(OutboundJob.step.desc()).limit(1))
    if not reminder:
        raise ValueError(f"No simulated reminder for {invoice.invoice_no}. Check Automation for pauses.")
    event_id = f"reply-{invoice.id}-{invoice.chase_cycle}-{key}"
    payload = {
        "email_id": event_id,
        "from": reminder.recipients[0],
        "to": [f"invoice-{invoice.reply_token}@{simulation.DOMAIN}"],
        "subject": "Re: " + reminder.subject,
        "text": f"{body}\n\nOn {now.date()}, Accounts wrote:\n> {reminder.body}",
        "message_id": f"<{event_id}@{simulation.DOMAIN}>",
        "headers": {"In-Reply-To": reminder.message_id},
    }
    return session.scalar(insert(InboundEvent).values(
        provider="simulation", provider_event_id=event_id, payload=payload,
        received_at=now, available_at=now,
    ).on_conflict_do_nothing().returning(InboundEvent.id)) is not None


def run(session: Session, args) -> tuple[int, int]:
    config = simulation.configuration(session)
    targets, replies = plan(args, set(session.scalars(select(Invoice.invoice_no))))
    invoices = {row.invoice_no: row for row in session.scalars(
        select(Invoice).where(Invoice.invoice_no.in_(targets)).order_by(Invoice.id).with_for_update()
    )}
    missing = targets - invoices.keys()
    if missing:
        raise ValueError("Import the missing invoices first: " + ", ".join(sorted(missing)))
    now = datetime.now(UTC)
    started = 0
    for invoice in invoices.values():
        if invoice.status == InvoiceStatus.READY:
            _new_cycle(session, invoice, now, config.playbook)
            session.add(ActivityLog(invoice_id=invoice.id, event_type="CHASING_STARTED",
                                    reason="Started simulated campaign. No email sent."))
            simulation.deliver(session, invoice, config, now)
            started += 1
    queued = sum(enqueue(session, invoices[number], body, key, now) for number, body, key in replies)
    return started, queued


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--scenario", choices=["demo"])
    mode.add_argument("--invoice", type=str.upper)
    mode.add_argument("--case", action="append", type=int, choices=range(1, 42), metavar="ID")
    mode.add_argument("--all-cases", action="store_true")
    parser.add_argument("--reply")
    args = parser.parse_args(argv)
    if args.invoice is not None:
        if not args.invoice.strip() or not args.reply or not args.reply.strip():
            parser.error("Use --invoice NUMBER with --reply TEXT")
    elif args.reply is not None:
        parser.error("--reply requires --invoice")
    return args


def main():
    args = parse_args()
    try:
        with Session(get_engine()) as session, session.begin():
            started, queued = run(session, args)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print(f"Started {started} simulated cycles. Queued {queued} new replies for the worker. No email sent.")


if __name__ == "__main__":
    main()
