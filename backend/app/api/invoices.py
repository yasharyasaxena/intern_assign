import csv
import io
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.services import lifecycle
from app.api.dependencies import check_operator_origin
from app.core.database import get_engine
from app.models import Customer, EmailMessage, Invoice, InvoiceStatus, MessageInvoice, OutboundJob


router = APIRouter(prefix="/api/v1", dependencies=[Depends(check_operator_origin)])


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
