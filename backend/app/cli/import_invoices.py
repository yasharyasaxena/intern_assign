"""Load invoice fixtures without starting a chase cycle."""

import argparse
import csv
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from sqlalchemy import Engine, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.database import get_engine
from app.models import ActivityLog, Customer, Invoice

CSV_COLUMNS = {
    "customer",
    "contact_name",
    "contact_email",
    "invoice_no",
    "invoice_date",
    "due_date",
    "amount_inr",
}
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
AMOUNT = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,2})?")


@dataclass(frozen=True)
class InvoiceRow:
    customer: str
    contact_name: str
    contact_email: str
    invoice_no: str
    invoice_date: date
    due_date: date
    amount_inr: Decimal


@dataclass(frozen=True)
class ImportResult:
    customer_count: int
    invoice_count: int
    total_amount_inr: Decimal
    customers_created: int
    invoices_created: int


def _required(row: dict[str, str], field: str, limit: int) -> str:
    value = row[field].strip()
    if not value or len(value) > limit or "\x00" in value:
        raise ValueError(f"{field} must contain 1 to {limit} characters")
    return value


def _iso_date(value: str) -> date:
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("dates must use YYYY-MM-DD")
    return parsed


def _parse_row(row: dict[str, str]) -> InvoiceRow:
    if None in row or any(value is None for value in row.values()):
        raise ValueError("row does not match the CSV header")
    address = _required(row, "contact_email", 254)
    if not EMAIL.fullmatch(address):
        raise ValueError("contact_email is invalid")
    invoice_date = _iso_date(row["invoice_date"].strip())
    due_date = _iso_date(row["due_date"].strip())
    if due_date < invoice_date:
        raise ValueError("due_date precedes invoice_date")
    amount_text = row["amount_inr"].strip()
    if not AMOUNT.fullmatch(amount_text) or Decimal(amount_text) <= 0:
        raise ValueError("amount_inr must be positive with up to two decimal places")
    return InvoiceRow(
        customer=_required(row, "customer", 250),
        contact_name=_required(row, "contact_name", 250),
        contact_email=address,
        invoice_no=_required(row, "invoice_no", 80),
        invoice_date=invoice_date,
        due_date=due_date,
        amount_inr=Decimal(amount_text),
    )


def _read_csv(path: Path) -> tuple[list[InvoiceRow], dict[str, tuple[str, str]]]:
    rows: list[InvoiceRow] = []
    contacts: dict[str, tuple[str, str]] = {}
    invoice_numbers: set[str] = set()
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file, strict=True)
        header = reader.fieldnames or []
        if len(header) != len(CSV_COLUMNS) or set(header) != CSV_COLUMNS:
            raise ValueError(f"{path}: unexpected invoice CSV columns")
        for values in reader:
            try:
                row = _parse_row(values)
                if row.invoice_no in invoice_numbers:
                    raise ValueError(f"duplicate invoice number {row.invoice_no}")
                contact = (row.contact_name, row.contact_email)
                if contacts.setdefault(row.customer, contact) != contact:
                    raise ValueError(f"conflicting contact details for {row.customer}")
            except ValueError as error:
                raise ValueError(f"{path}:{reader.line_num}: {error}") from error
            rows.append(row)
            invoice_numbers.add(row.invoice_no)
    if not rows:
        raise ValueError(f"{path}: no invoice rows")
    return rows, contacts


def import_invoices(path: Path, engine: Engine) -> ImportResult:
    rows, contacts = _read_csv(path)
    customers_created = invoices_created = 0
    customer_ids: dict[str, int] = {}
    with Session(engine) as session, session.begin():
        for name, (contact_name, contact_email) in sorted(contacts.items()):
            customer_id = session.scalar(
                insert(Customer)
                .values(
                    name=name, contact_name=contact_name, contact_email=contact_email
                )
                .on_conflict_do_nothing(index_elements=[Customer.name])
                .returning(Customer.id)
            )
            if customer_id is None:
                customer = session.scalars(
                    select(Customer).where(Customer.name == name)
                ).one()
                if (customer.contact_name, customer.contact_email) != (
                    contact_name,
                    contact_email,
                ):
                    raise ValueError(
                        f"CSV conflicts with existing contact details for {name}"
                    )
                customer_id = customer.id
            else:
                customers_created += 1
            customer_ids[name] = customer_id

        for row in sorted(rows, key=lambda row: row.invoice_no):
            fields = {
                "customer_id": customer_ids[row.customer],
                "invoice_date": row.invoice_date,
                "due_date": row.due_date,
                "amount_inr": row.amount_inr,
            }
            invoice_id = session.scalar(
                insert(Invoice)
                .values(invoice_no=row.invoice_no, **fields)
                .on_conflict_do_nothing(index_elements=[Invoice.invoice_no])
                .returning(Invoice.id)
            )
            if invoice_id is None:
                invoice = session.scalars(
                    select(Invoice).where(Invoice.invoice_no == row.invoice_no)
                ).one()
                if any(
                    getattr(invoice, name) != value for name, value in fields.items()
                ):
                    raise ValueError(
                        f"CSV conflicts with existing invoice {row.invoice_no}"
                    )
                continue
            session.add(
                ActivityLog(
                    invoice_id=invoice_id,
                    event_type="INVOICE_IMPORTED",
                    reason="Imported from CSV",
                )
            )
            invoices_created += 1

    return ImportResult(
        customer_count=len(contacts),
        invoice_count=len(rows),
        total_amount_inr=sum((row.amount_inr for row in rows), start=Decimal(0)),
        customers_created=customers_created,
        invoices_created=invoices_created,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_path", type=Path)
    args = parser.parse_args()
    try:
        result = import_invoices(args.csv_path, get_engine())
    except (OSError, ValueError, RuntimeError, csv.Error) as error:
        parser.exit(1, f"Import failed: {error}\n")
    print(
        f"{result.invoice_count} invoices across {result.customer_count} customers, "
        f"INR {result.total_amount_inr:.2f} total. "
        f"Created {result.invoices_created} invoices and {result.customers_created} customers."
    )


if __name__ == "__main__":
    main()
