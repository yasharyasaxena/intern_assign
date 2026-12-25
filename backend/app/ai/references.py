"""Check statement evidence against the verified customer's invoice context."""

import calendar
import re
import unicodedata
from decimal import Decimal

from app.ai.schemas import ClassificationError, INTENTS
from app.ai.validation import validate_analysis, validate_details


NUMBER = re.compile(r"(?<!\w)(?:inv(?:oice)?[\s-]*#?\s*|#)(\d+)\b", re.I)
BARE = re.compile(r"(?<![\w.,/#-])\d{3,}(?!\w|[.,/]\d)")
UNCERTAIN = re.compile(r"\b(?:one|some|either|any)\s+(?:of\b|remaining\b|other\b)|\beither bill\b", re.I)
GROUP = re.compile(r"\b(?:all|both|every|everything|entire|complete|each)\b", re.I)
OTHERS = re.compile(r"\b(?:the )?(?:others?|remaining (?:invoices|bills|two|three))\b", re.I)
EXCEPT = re.compile(r"\b(?:except|excluding|other than|apart from)\b", re.I)
AMOUNT = re.compile(r"(?:\u20b9|inr|rs\.?)?\s*(\d[\d,]*(?:\.\d+)?)\s+(?:invoice|bill)\b", re.I)
COUNTS = {"both": 2, "two": 2, "three": 3, "2": 2, "3": 3}


def mentions(text: str) -> set[str]:
    return {"INV-" + m[1] for m in NUMBER.finditer(text)}


def _numbers(text, available):
    found = mentions(text)
    for m in BARE.finditer(text):
        if re.search(r"(?:\u20b9|inr|rs\.?)\s*$", text[:m.start()], re.I):
            continue
        number = "INV-" + m[0]
        if number in available:
            found.add(number)
    return found


def _scope(text, kind, original, rows, thread=()):
    """Return the independently verifiable set or an empty set for ambiguity."""
    active = {n for n, row in rows.items() if row.get("status") not in {"READY", "PAID", "CLOSED"}}
    ids = _numbers(text, rows)
    if kind == "ambiguous" or UNCERTAIN.search(text) or ids - active:
        return set()
    if kind == "original" and (EXCEPT.search(text) or ids or OTHERS.search(text)):
        return set()
    if EXCEPT.search(text):
        excluded = _numbers(EXCEPT.split(text)[-1], rows)
        return active - excluded if excluded and GROUP.search(text) else set()
    if re.search(r"\bnot\s+(?:inv|#|\d)", text, re.I):
        correction = re.split(r"\b(?:meant|mean|instead)\b", text, flags=re.I)
        return _numbers(correction[-1], rows) if len(correction) == 2 else set()
    if ids:
        return ids if kind == "explicit" else set()
    amount = AMOUNT.search(text)
    if amount:
        if kind != "relative":
            return set()
        value = Decimal(amount[1].replace(",", ""))
        hits = {n for n in active if Decimal(rows[n]["outstanding"]) == value}
        return hits if len(hits) == 1 else set()
    if kind == "original" and re.search(r"\b(?:oldest|earliest)\b", text, re.I):
        return set()
    dates = {n: rows[n].get("invoice_date") for n in active}
    if dates and all(dates.values()):
        if re.search(r"\b(?:oldest|earliest)\b", text, re.I):
            hits = {n for n in active if dates[n] == min(dates.values())}
            return hits if len(hits) == 1 else set()
        for month in range(1, 13):
            if re.search(rf"\b{calendar.month_name[month]}\s+(invoices?|bills?)\b", text, re.I):
                if kind != "relative":
                    return set()
                hits = {n for n in active if int(dates[n][5:7]) == month}
                plural = re.search(r"\b(invoices|bills)\b", text, re.I)
                return hits if plural or len(hits) == 1 else set()
    if re.search(r"\bthis(?: one| invoice)? (?:along with|and|plus) the other one\b", text, re.I):
        return active if original in active and len(active) == 2 and kind in ("relative", "group") else set()
    if OTHERS.search(text):
        if original not in active or kind != "relative":
            return set()
        scope = active - {original}
        if re.search(r"\bother (?:one|invoice|bill)\b", text, re.I) and len(scope) != 1:
            return set()
    elif kind == "group" and thread and set(thread) <= active:
        scope = set(thread)
    elif kind == "group" and GROUP.search(text):
        scope = active
    elif kind == "original" and original in active and not re.search(
        r"\b(?:all|both|everything|every|entire|invoices|bills)\b", text, re.I
    ):
        return {original}
    else:
        return set()
    count = re.search(r"\b(both|two|three|[23](?=\s+(?:invoices?|bills?)))\b", text, re.I)
    return scope if not count or len(scope) == COUNTS[count[1].lower()] else set()


CONTINUATION = re.compile(
    r"^(?:(?:and|then)\s+)?(?:the\s+)?(?:balance|rest|remaining(?!\s+(?:invoices?|bills?))|remainder)\b", re.I
)


def _merge(existing, entry):
    if existing == entry:
        return
    if entry["intent"] == "dispute":
        reasons = [existing["dispute_reason"], entry["dispute_reason"]]
        existing["dispute_reason"] = "\n".join(dict.fromkeys(filter(None, reasons))) or None
        return
    if entry["intent"] != "promise_to_pay":
        raise ClassificationError("Conflicting statements for one invoice and intent")
    parts = existing["promises"] + entry["promises"]
    # A full-balance promise cannot coexist with another full-balance promise.
    # A remaining-balance instalment must come last.
    if any(part["amount"] in (None, "remaining") for part in parts[:-1]):
        raise ClassificationError("Conflicting full-balance promises")
    if parts and parts[-1]["amount"] is None:
        raise ClassificationError("Multiple promises require explicit amounts or remaining")
    existing["promises"] = parts


def _restore_symbols(text, body):
    """Recover a provider's NUL substitution only for a unique verbatim symbol match."""
    if not isinstance(text, str) or "\x00" not in text:
        return text
    # Never let replacement characters stand in for words, numbers or operators.
    masked = "".join("\x00" if unicodedata.category(ch) in ("So", "Sc") else ch for ch in body)
    start = masked.find(text)
    if start < 0 or masked.find(text, start + 1) >= 0:
        raise ClassificationError("Invalid text in reply classification")
    return body[start:start + len(text)]


def resolve_statements(result, body, invoices, original, thread=()):
    rows = {row["invoice_no"]: row for row in invoices}
    statements = result.get("statements") if isinstance(result, dict) else None
    if not rows or not isinstance(statements, list) or not 1 <= len(statements) <= 64:
        raise ClassificationError("Expected one or more reply statements")
    entries, records = {}, []
    last_end = 0
    for statement in statements:
        if not isinstance(statement, dict):
            raise ClassificationError("Invalid statement")
        kind = statement.get("reference_type")
        quote = statement.get("evidence")
        ids = statement.get("invoice_numbers")
        intent = statement.get("intent")
        if (kind not in ("original", "explicit", "group", "relative", "ambiguous")
                or not isinstance(intent, str) or intent not in INTENTS
                or not isinstance(quote, str) or not quote.strip()
                or not isinstance(ids, list) or any(not isinstance(n, str) or n not in rows for n in ids)):
            raise ClassificationError("Invalid statement or unverified invoice")
        quote = _restore_symbols(quote.strip(), body)
        reason = _restore_symbols(statement.get("dispute_reason"), body)
        pos = body.find(quote, last_end)
        adjacent = pos >= last_end and not body[last_end:pos].strip(" \t\r\n.,;:!?")
        previous = records[-1]["invoice_numbers"] if records and adjacent else []
        if pos >= 0:
            last_end = pos + len(quote)
        elif quote in body:
            last_end = len(body)
        ids_in_quote = _numbers(quote, rows)
        # Only inherit from the immediately preceding, unambiguous statement.
        if (previous and kind != "ambiguous" and not ids_in_quote
                and CONTINUATION.match(quote) and not UNCERTAIN.search(quote)
                and not OTHERS.search(quote) and not EXCEPT.search(quote)):
            scope = set(previous) if set(ids) == set(previous) else set()
            kind = records[-1]["reference_type"]
        else:
            # Normalize the label only when the independent ID evidence agrees.
            if kind == "explicit" and not ids_in_quote and ids == [original]:
                kind = "original"
            elif kind == "original" and ids_in_quote == {original}:
                kind = "explicit"
            scope = _scope(quote, kind, original, rows, thread)
        if quote not in body or (kind == "original" and ids and original not in ids):
            scope = set()
        if set(ids) != scope and kind != "original":
            scope = set()
        # A provider can omit an exclusion or qualifier by quoting only the invoice ID.
        if len(statements) == 1 and scope and scope != _scope(body, kind, original, rows, thread):
            scope = set()
        # Validate statement details even on unresolved references before JSONB storage.
        details = validate_details(intent, {**statement, "dispute_reason": reason})
        records.append({
            "intent": intent, "evidence": quote if quote in body else None,
            "invoice_numbers": sorted(scope), "reference_type": kind if scope else "ambiguous",
            "promises": details["promises"], "dispute_reason": details["dispute_reason"],
        })
        for number in sorted(scope):
            key = number, intent
            normalized = {**details, "invoice_no": number, "intent": intent}
            if key in entries:
                _merge(entries[key], normalized)
            else:
                entries[key] = normalized
    # A courtesy or acknowledgement alongside an action is still visible in
    # statements, but "other" only describes invoices with no actionable intent.
    for number in {n for n, intent in entries if intent != "other"}:
        entries.pop((number, "other"), None)
    clean = validate_analysis({**result, "invoices": list(entries.values())}, set(rows))
    # The provider reports one total per email. Never assign it to a partial set of claims.
    claims = [r for r in records if r["intent"] == "payment_claim"]
    if not claims or any(not r["invoice_numbers"] for r in claims):
        clean["claimed_amount"] = clean["payment_reference"] = None
    return {**clean, "statements": records}
