"""Read and resolve the collections workspace."""

import csv
import io
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import lifecycle, outbound
from app.classifier import classifier_identity
from app.db import get_engine
from app.models import (
    ActivityLog, AutomationSettings, Customer, EmailMessage, Invoice, InvoiceStatus,
    MessageInvoice, OutboundJob, PaymentClaim, PaymentPromise, ReviewTask,
)

def check_operator_origin(request: Request):
    origin = request.headers.get("origin")
    local_origin = f"{request.url.scheme}://{request.url.netloc}"
    if request.method == "POST" and origin and origin != local_origin:
        raise HTTPException(status_code=403, detail="Workspace actions require a same-origin request")


router = APIRouter(prefix="/api/v1", dependencies=[Depends(check_operator_origin)])


class Allocation(BaseModel):
    invoiceId: str
    amount: str


class Decision(BaseModel):
    action: Literal[
        "confirm_payment", "confirm_partial_payment", "payment_not_received",
        "resolve_dispute", "resume", "close",
    ]
    allocations: list[Allocation] | None = Field(default=None, max_length=100)
    amount: str | None = None
    note: str | None = Field(default=None, max_length=2000)


@router.get("/workspace")
def workspace():
    with Session(get_engine()) as session:
        registered = session.execute(select(Invoice, Customer.name).join(
            Customer, Invoice.customer_id == Customer.id,
        ).order_by(Invoice.invoice_no)).all()
        invoices = {invoice.id: invoice for invoice, _ in registered}
        names = {invoice.id: name for invoice, name in registered}
        logs = session.scalars(select(ActivityLog).order_by(
            ActivityLog.created_at.desc(), ActivityLog.id.desc(),
        ).limit(1000)).all()
        latest = {}
        for invoice_id, occurred_at in session.execute(select(
            MessageInvoice.invoice_id, func.max(EmailMessage.occurred_at),
        ).join(EmailMessage, MessageInvoice.message_id == EmailMessage.id).group_by(
            MessageInvoice.invoice_id,
        )):
            latest[invoice_id] = occurred_at
        activity = []
        history = {}
        for log in logs:
            invoice = invoices.get(log.invoice_id)
            item = {
                "id": str(log.id), "invoiceId": invoice.invoice_no if invoice else "",
                "timestamp": log.created_at, "title": log.event_type.replace("_", " ").capitalize(),
                "reason": log.reason, "customer": names.get(log.invoice_id),
            }
            activity.append(item)
            history.setdefault(log.invoice_id, []).append(item)
        promises = {}
        for promise in session.scalars(select(PaymentPromise).where(
            PaymentPromise.status.in_(("ACTIVE", "OVERDUE")),
        ).order_by(PaymentPromise.promised_date, PaymentPromise.id)):
            promises.setdefault(promise.invoice_id, promise)
        tasks = session.scalars(select(ReviewTask).where(
            ReviewTask.status == "OPEN",
        ).order_by(ReviewTask.created_at, ReviewTask.id)).all()
        sources = {task.source_message_id for task in tasks if task.source_message_id is not None}
        messages = {msg.id: msg for msg in session.scalars(select(EmailMessage).where(EmailMessage.id.in_(sources)))}
        claims = {claim.source_message_id: claim for claim in session.scalars(
            select(PaymentClaim).where(PaymentClaim.source_message_id.in_(sources), PaymentClaim.status == "PENDING"),
        )}
        groups = {}
        for task in tasks:
            if task.kind == "PAYMENT_REVIEW" and task.invoice_id in invoices:
                invoice = invoices[task.invoice_id]
                if invoice.status not in lifecycle.TERMINAL:
                    groups.setdefault(task.source_message_id, []).append({
                        "invoiceId": str(invoice.id), "invoiceNumber": invoice.invoice_no,
                        "outstanding": float(lifecycle.outstanding(invoice)),
                    })
        by_invoice = {}
        reviews = []
        for task in tasks:
            if task.invoice_id not in invoices or task.kind not in lifecycle.ORDER:
                continue
            msg = messages.get(task.source_message_id)
            claim = claims.get(task.source_message_id)
            promise = promises.get(task.invoice_id)
            item = {
                "id": str(task.id), "invoiceId": str(task.invoice_id), "status": task.kind,
                "reason": task.reason, "createdAt": task.created_at,
                "reply": msg.body if msg else None,
                "claimedAmount": float(claim.amount_inr) if claim and claim.amount_inr is not None else None,
                "allocationCandidates": groups.get(task.source_message_id, []) if task.kind == "PAYMENT_REVIEW" else [],
                "promiseDate": promise.promised_date if promise else None,
                "promiseAmount": float(promise.amount_inr) if promise else None,
            }
            by_invoice.setdefault(task.invoice_id, item)
            reviews.append(item)
        records = []
        for invoice, customer in registered:
            promise = promises.get(invoice.id)
            detail = by_invoice.get(invoice.id, {})
            records.append({
                "id": str(invoice.id), "invoiceNumber": invoice.invoice_no, "customer": customer,
                "amount": float(invoice.amount_inr), "outstanding": float(lifecycle.outstanding(invoice)),
                "status": invoice.status.value, "due": invoice.due_date,
                "nextAction": invoice.next_action_at, "progress": invoice.current_step,
                "lastCommunication": latest.get(invoice.id), "history": history.get(invoice.id, []),
                "promisedDate": promise.promised_date if promise else None,
                "promisedAmount": float(promise.amount_inr) if promise else None,
                "reason": detail.get("reason"), "reply": detail.get("reply"),
                "claimedAmount": detail.get("claimedAmount"),
            })
        return {"invoices": records, "activity": activity, "reviews": reviews}


def csv_cell(value: str) -> str:
    # Spreadsheet applications may evaluate text columns that begin with a formula.
    if value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


@router.get("/invoices/export", response_class=Response)
def invoice_export(
    q: Annotated[str, Query(max_length=250)] = "",
    status: InvoiceStatus | None = None,
    customer: Annotated[str | None, Query(max_length=250)] = None,
    sort: Literal["invoice", "amount_desc", "due", "customer"] = "invoice",
):
    query = select(Invoice, Customer.name).join(Customer, Invoice.customer_id == Customer.id)
    if term := q.strip():
        query = query.where(
            Invoice.invoice_no.icontains(term, autoescape=True)
            | Customer.name.icontains(term, autoescape=True)
        )
    if status is not None:
        query = query.where(Invoice.status == status)
    if customer:
        query = query.where(Customer.name == customer)
    order = {
        "invoice": Invoice.invoice_no,
        "amount_desc": (Invoice.amount_inr - Invoice.paid_amount_inr).desc(),
        "due": Invoice.due_date,
        "customer": func.lower(Customer.name),
    }
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("Invoice", "Customer", "Status", "Due date", "Amount INR", "Outstanding INR"))
    with Session(get_engine()) as session:
        for invoice, name in session.execute(query.order_by(order[sort], Invoice.invoice_no)):
            writer.writerow((
                csv_cell(invoice.invoice_no), csv_cell(name), invoice.status.value, invoice.due_date,
                f"{invoice.amount_inr:.2f}", f"{lifecycle.outstanding(invoice):.2f}",
            ))
    return Response(
        output.getvalue().encode("utf-8-sig"),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="follow-up-invoices.csv"'},
    )


@router.get("/invoices/{invoice_id}/messages")
def invoice_messages(invoice_id: int):
    with Session(get_engine()) as session:
        if session.get(Invoice, invoice_id) is None:
            raise HTTPException(status_code=404, detail="Invoice not found")
        messages = session.execute(
            select(EmailMessage, OutboundJob.status)
            .join(MessageInvoice, MessageInvoice.message_id == EmailMessage.id)
            .outerjoin(OutboundJob, OutboundJob.message_id == EmailMessage.id)
            .where(MessageInvoice.invoice_id == invoice_id)
            .order_by(EmailMessage.occurred_at, EmailMessage.id)
        )
        return {"messages": [{
            "id": str(message.id), "direction": message.direction, "subject": message.subject,
            "body": message.body, "occurredAt": message.occurred_at, "deliveryStatus": job_status,
        } for message, job_status in messages]}


@router.post("/reviews/{task_id}/resolve")
def resolve(task_id: int, decision: Decision):
    try:
        with Session(get_engine()) as session, session.begin():
            lifecycle.resolve(session, task_id, decision)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from None
    except lifecycle.Conflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    return {"resolved": True}


@router.get("/automation/status")
def automation_status():
    with Session(get_engine()) as session:
        settings = session.get(AutomationSettings, 1)
        counts = dict(session.execute(select(
            Invoice.status, func.count(Invoice.id),
        ).group_by(Invoice.status)).all())
        error = None
        config = {}
        classifier = None
        try:
            config = outbound.validate_configuration(session)
            classifier = classifier_identity()
        except (ValueError, RuntimeError, OSError) as exception:
            error = str(exception)
        return {
            "paused": settings.paused if settings else False,
            "ready": counts.get(InvoiceStatus.READY, 0),
            "chasing": counts.get(InvoiceStatus.CHASING, 0),
            "configured": error is None, "configurationError": error,
            "capacityWarning": config.get("capacity_warning"),
            "classifier": classifier,
        }


@router.post("/automation/start")
def start():
    try:
        with Session(get_engine()) as session, session.begin():
            count = outbound.start_campaign(session, datetime.now(UTC))
            classifier_identity()
    except (ValueError, RuntimeError, OSError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    return {"started": count}


@router.post("/automation/pause")
def pause():
    with Session(get_engine()) as session, session.begin():
        outbound.set_paused(session, True)
    return {"paused": True}


@router.post("/automation/resume")
def resume():
    with Session(get_engine()) as session, session.begin():
        outbound.set_paused(session, False)
    return {"paused": False}
