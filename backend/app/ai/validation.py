import re
from datetime import date
from decimal import Decimal

from app.ai.schemas import ClassificationError, INTENTS


AMOUNT = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,2})?")
GROUPED_AMOUNT = re.compile(
    r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,2}(?:,[0-9]{2})+,[0-9]{3})(?:\.[0-9]{1,2})?"
)


def _amount(value: object, *, remaining: bool = False) -> str | None:
    if value is None or remaining and value == "remaining":
        return value
    if isinstance(value, str):
        if GROUPED_AMOUNT.fullmatch(value):
            value = value.replace(",", "")
        if AMOUNT.fullmatch(value) and Decimal(value) > 0:
            return value
    raise ClassificationError("Invalid amount in reply classification")


def _text(value: object, limit: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise ClassificationError("Invalid text in reply classification")
    return value.strip() or None


def validate_details(intent: str, entry: dict) -> dict:
    promises = entry.get("promises")
    if not isinstance(promises, list) or len(promises) > 12:
        raise ClassificationError("Invalid payment promises")
    cleaned_promises = []
    if intent == "promise_to_pay":
        for promise in promises:
            if not isinstance(promise, dict):
                raise ClassificationError("Invalid payment promise")
            due = promise.get("date")
            if due is not None:
                try:
                    if (
                        not isinstance(due, str)
                        or date.fromisoformat(due).isoformat() != due
                    ):
                        raise ValueError()
                except ValueError:
                    due = None
            cleaned_promises.append(
                {
                    "amount": _amount(promise.get("amount"), remaining=True),
                    "date": due,
                }
            )
    return {
        "promises": cleaned_promises,
        "dispute_reason": _text(entry.get("dispute_reason"), 3000),
    }


def validate_analysis(result: dict, candidates: set[str]) -> dict:
    if not isinstance(result, dict):
        raise ClassificationError("Invalid reply classification")
    entries = result.get("invoices")
    if not isinstance(entries, list) or len(entries) > 4 * len(candidates):
        raise ClassificationError("Invalid invoice classifications")
    seen = set()
    clean = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ClassificationError("Invalid invoice classification")
        invoice_no, intent = entry.get("invoice_no"), entry.get("intent")
        if (
            not isinstance(invoice_no, str)
            or invoice_no not in candidates
            or not isinstance(intent, str)
            or intent not in INTENTS
        ):
            raise ClassificationError(
                "Classification references an unverified invoice or intent"
            )
        if (invoice_no, intent) in seen:
            raise ClassificationError("Duplicate invoice classification")
        seen.add((invoice_no, intent))
        clean.append({"invoice_no": invoice_no, "intent": intent, **validate_details(intent, entry)})
    return {
        "invoices": clean,
        "claimed_amount": _amount(result.get("claimed_amount")),
        "payment_reference": _text(result.get("payment_reference"), 500),
    }
