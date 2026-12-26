"""Check statement evidence against the verified customer's invoice context."""

import calendar
import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation

from app.ai.schemas import ClassificationError, INTENTS, SCOPES, SELECTOR_FIELDS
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

REFERENCE_TYPES = {
    "original": {"original"},
    "explicit": {"explicit"},
    "thread": {"group"},
    "all_active": {"group", "relative"},
    "other_active": {"relative", "group"},
    "oldest": {"relative"},
    "invoice_month": {"relative"},
    "outstanding_amount": {"relative"},
    "previous": {"original", "explicit", "group", "relative"},
    "unresolved": {"ambiguous"},
}
QUALIFIER = re.compile(
    r"\b(?:except|excluding|other than|apart from|unless|if|provided that|"
    r"rather than|instead|not|only|subject to|depending on|as long as)\b", re.I,
)
NEGATED_ID = re.compile(r"\bnot\s+(?=(?:inv|#|\d))", re.I)
NUMERIC_COUNT = re.compile(r"\b(\d{1,2})[ \t]+(?:invoices|bills)\b", re.I)
BALANCE_REFERENCE = re.compile(r"\b(?:balance|rest|remaining|remainder|instal+ments?)\b", re.I)
OTHER_REFERENCE = re.compile(r"\b(?:other|others|remaining)\b", re.I)
SINGULAR_OTHER = re.compile(r"\bother\s+(?:one|invoice|bill)\b", re.I)
COMBINED_REFERENCE = re.compile(
    r"\bthis(?:\s+(?:one|invoice|bill))?\s+(?:along with|and|plus)\s+the\s+other\s+(?:one|invoice|bill)\b",
    re.I,
)


def _structured_scope(statement, quote, original, rows, thread, previous):
    """Verify one structured selector against the trusted invoice snapshot."""
    selector = statement.get("scope")
    count = statement.get("expected_count")
    excluded = statement.get("excluded_invoice_numbers")
    value = statement.get("reference_value")
    evidence = _restore_symbols(statement.get("selector_evidence"), quote)
    kind = statement["reference_type"]
    if (not SELECTOR_FIELDS <= statement.keys()
            or not isinstance(selector, str) or selector not in SCOPES
            or kind not in REFERENCE_TYPES[selector]
            or count is not None and (type(count) is not int or count <= 0)
            or not isinstance(excluded, list)
            or any(not isinstance(n, str) or n not in rows for n in excluded)
            or len(set(excluded)) != len(excluded)
            or value is not None and not isinstance(value, str)
            or evidence is not None and (not isinstance(evidence, str) or not evidence.strip())):
        raise ClassificationError("Invalid structured invoice reference")
    if selector == "unresolved" or UNCERTAIN.search(quote):
        return set()
    if evidence is not None and evidence not in quote:
        return set()
    named = _numbers(quote, rows)
    if (selector in {"explicit", "original", "thread", "all_active"}
            and previous and set(statement["invoice_numbers"]) == set(previous)
            and not named and not excluded and value is None and CONTINUATION.match(quote)):
        # A model can repeat the previous label on an adjacent balance clause.
        selector, evidence = "previous", quote
    if evidence is None and selector in {
        "all_active", "other_active", "oldest", "invoice_month", "outstanding_amount", "previous",
    }:
        return set()
    if value is not None and selector not in {"invoice_month", "outstanding_amount"}:
        return set()

    active = {n for n, row in rows.items() if row.get("status") not in {"READY", "PAID", "CLOSED"}}
    exclusions = set(excluded)
    exclusion = EXCEPT.search(quote)
    negation = NEGATED_ID.search(quote)
    if exclusions:
        if exclusion:
            named_exclusions = _numbers(quote[exclusion.end():], rows)
        elif negation:
            negative_clause = re.split(
                r"\b(?:meant|mean|instead)\b", quote[negation.end():], maxsplit=1, flags=re.I,
            )
            named_exclusions = _numbers(negative_clause[0], rows) if len(negative_clause) == 2 else set()
        else:
            named_exclusions = set()
        if exclusions != named_exclusions:
            return set()
    elif exclusion or negation:
        return set()
    if named - set(rows):
        return set()

    combined = (
        evidence is not None and count == 2 and len(active) == 2 and original in active
        and COMBINED_REFERENCE.search(evidence)
    )
    if selector == "other_active" and combined:
        selector = "all_active"
    if selector == "original":
        if named - {original} or GROUP.search(quote) or OTHERS.search(quote):
            return set()
        targets = {original}
    elif selector == "explicit":
        if NUMBER.fullmatch(quote) or BARE.fullmatch(quote):
            return set()
        targets = named
    elif selector == "thread":
        targets = set(thread)
    elif selector == "all_active":
        if not GROUP.search(evidence) and not combined:
            return set()
        targets = active
    elif selector == "other_active":
        if original not in active or not OTHER_REFERENCE.search(evidence):
            return set()
        targets = active - {original}
        if SINGULAR_OTHER.search(evidence) and len(targets) != 1:
            return set()
    elif selector == "previous":
        if (not previous or named or exclusions or OTHERS.search(quote)
                or not BALANCE_REFERENCE.search(evidence)):
            return set()
        targets = set(previous)
    else:
        targets = _reference_value_targets(selector, active, rows, value, evidence)
    targets -= exclusions
    if not targets <= active or named - exclusions - targets:
        return set()
    if set(statement["invoice_numbers"]) != targets:
        return set()
    numeric_counts = {int(match[1]) for match in NUMERIC_COUNT.finditer(evidence or "")}
    if (count is not None and len(targets) != count
            or numeric_counts and numeric_counts != {len(targets)}):
        return set()
    return targets


def _reference_value_targets(selector, active, rows, value, evidence):
    if selector == "outstanding_amount":
        if value is None or not re.fullmatch(r"\d{1,12}(?:\.\d{1,2})?", value):
            return set()
        amount = Decimal(value)
        quoted_values = re.findall(r"(?<!\w)\d[\d,]*(?:\.\d+)?", evidence)
        if amount not in {Decimal(part.replace(",", "")) for part in quoted_values}:
            return set()
        try:
            hits = {n for n in active if Decimal(rows[n]["outstanding"]) == amount}
        except (KeyError, TypeError, InvalidOperation):
            return set()
        return hits if len(hits) == 1 else set()

    try:
        dates = {n: date.fromisoformat(rows[n]["invoice_date"]) for n in active}
    except (KeyError, TypeError, ValueError):
        return set()
    if selector == "oldest":
        earliest = min(dates.values(), default=None)
        hits = {n for n in dates if dates[n] == earliest}
        return hits if len(hits) == 1 else set()
    if value is None or not re.fullmatch(r"(?:\d{4}-)?(?:0[1-9]|1[0-2])", value):
        return set()
    # Require the selected month to appear in the quote in either numeric or
    # English calendar notation. Uncheckable selectors remain unresolved.
    month = int(value[-2:])
    month_names = (calendar.month_name[month], calendar.month_abbr[month])
    if (not any(re.search(rf"\b{re.escape(name)}\b", evidence, re.I) for name in month_names)
            and not re.search(rf"(?<!\d){re.escape(value)}(?!\d)", evidence)):
        return set()
    year = int(value[:4]) if len(value) == 7 else None
    if year is not None and not re.search(rf"\b{year}\b", evidence):
        return set()
    return {n for n, d in dates.items() if d.month == month and (year is None or d.year == year)}


def _evidence_spans(statements, body):
    """Find each verbatim quote in order, rejecting overlap and partial words."""
    spans = []
    cursor = 0
    for statement in statements:
        quote = statement.get("evidence") if isinstance(statement, dict) else None
        if not isinstance(quote, str) or not quote.strip():
            raise ClassificationError("Missing statement evidence")
        quote = _restore_symbols(quote.strip(), body)
        start = body.find(quote, cursor)
        end = start + len(quote)
        partial = start >= 0 and (
            (start > 0 and body[start - 1].isalnum() and quote[0].isalnum())
            or (end < len(body) and body[end].isalnum() and quote[-1].isalnum())
        )
        if start < 0 or partial:
            spans.append((quote, None, None))
        else:
            spans.append((quote, start, end))
            cursor = end
    return spans


def _safe_evidence(body, spans, index, rows, intent):
    quote, start, end = spans[index]
    if start is None:
        return False
    before = next((e for _, _, e in reversed(spans[:index]) if e is not None), 0)
    following = next(((q, s) for q, s, _ in spans[index + 1:] if s is not None), ("", len(body)))
    after_quote, after_start = following
    before_gap = body[before:start]
    after_gap = body[end:after_start]
    for gap in (before_gap, after_gap):
        if _numbers(gap, rows) or intent != "other" and QUALIFIER.search(gap):
            return False
    if intent == "other":
        return True
    attached = after_quote.lstrip(" ,;:\t\r\n")
    lead_word = QUALIFIER.match(attached)
    if lead_word and (lead_word[0].lower() in {"except", "excluding", "unless", "if"}
                      or not re.search(r"[.!?]", quote[-1:] + after_gap)):
        return False
    return True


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


def _legacy_statement_scope(body, quote, kind, ids, rows, original, thread, records, cursor, count):
    """Read saved pre-selector provider outputs during offline replay."""
    pos = body.find(quote, cursor)
    adjacent = pos >= cursor and not body[cursor:pos].strip(" \t\r\n.,;:!?")
    previous = records[-1]["invoice_numbers"] if records and adjacent else []
    if pos >= 0:
        cursor = pos + len(quote)
    elif quote in body:
        cursor = len(body)
    named = _numbers(quote, rows)
    if (previous and kind != "ambiguous" and not named and CONTINUATION.match(quote)
            and not any(pattern.search(quote) for pattern in (UNCERTAIN, OTHERS, EXCEPT))):
        targets = set(previous)
        kind = records[-1]["reference_type"]
    else:
        if kind == "explicit" and not named and ids == [original]:
            kind = "original"
        elif kind == "original" and named == {original}:
            kind = "explicit"
        targets = _scope(quote, kind, original, rows, thread)
    if quote not in body or (kind == "original" and ids and original not in ids):
        targets = set()
    if set(ids) != targets and kind != "original":
        targets = set()
    if count == 1 and targets and targets != _scope(body, kind, original, rows, thread):
        targets = set()
    return targets, kind, cursor


def resolve_statements(result, body, invoices, original, thread=(), *, require_structured=False):
    rows = {row["invoice_no"]: row for row in invoices}
    statements = result.get("statements") if isinstance(result, dict) else None
    if not rows or not isinstance(statements, list) or not 1 <= len(statements) <= 64:
        raise ClassificationError("Expected one or more reply statements")
    structured = require_structured or any(
        isinstance(statement, dict) and SELECTOR_FIELDS.intersection(statement)
        for statement in statements
    )
    spans = _evidence_spans(statements, body) if structured else None
    entries, records = {}, []
    last_end = 0
    for index, statement in enumerate(statements):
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
        if structured:
            _, pos, _ = spans[index]
            previous = []
            if index and pos is not None and spans[index - 1][2] is not None:
                gap = body[spans[index - 1][2]:pos].strip(" \t\r\n.,;:!?").lower()
                if gap in ("", "and", "then", "and then") and records[-1]["intent"] in {
                    "payment_claim", "promise_to_pay",
                }:
                    previous = records[-1]["invoice_numbers"]
            scope = _structured_scope(
                statement, quote, original, rows, thread,
                previous if intent == "promise_to_pay" else [],
            )
            if not _safe_evidence(body, spans, index, rows, intent):
                scope = set()
            if scope and statement["scope"] == "previous":
                kind = records[-1]["reference_type"]
        else:
            scope, kind, last_end = _legacy_statement_scope(
                body, quote, kind, ids, rows, original, thread, records, last_end, len(statements),
            )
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
