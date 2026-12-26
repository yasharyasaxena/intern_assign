"""Benchmark invoice targeting against fixtures without sending email."""
import argparse
from collections import Counter
from dataclasses import replace
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
from pathlib import Path
from statistics import median
import sys
import time

from app.ai.classifier import classifier_identity, extract_reply
from app.ai.prompts import POLICY
from app.ai.providers import gemini, ollama
from app.ai.references import resolve_statements
from app.ai.schemas import ClassificationError, SCHEMA
from app.cli.evaluate_replies import CLAIMS, FIXTURE_DIR, PROMISE_DATES
from app.cli.simulate_emails import save, simulate


def expectation(case, context, pairs=None, dates=None, claim=None, installments=None, unresolved=None):
    expected = set(case.invoice_numbers)
    if case.number == 2:
        expected = {"INV-101", "INV-102"}
    if pairs is None:
        pairs = sorted((number, intent) for number in expected for intent in case.expected_intents)
    return {
        "id": case.number,
        "input": context,
        "heading_pairs": sorted(
            (number, intent) for number in case.invoice_numbers for intent in case.expected_intents
        ),
        "pairs": sorted(pairs),
        "dates": sorted(PROMISE_DATES[case.number]) if case.number in PROMISE_DATES else dates,
        "claim": CLAIMS.get(case.number, claim),
        "installments": installments,
        "unresolved": unresolved,
    }


def scenarios(folder):
    cases, inputs, _ = simulate(folder, group_subjects=True)
    result = []
    for case in cases:
        installments = {
            8: [["20000", "2026-12-25"], ["remaining", None]],
            41: [["50000", "2026-12-28"], ["remaining", "2027-01-10"]],
        }.get(case.number)
        result.append(expectation(case, inputs[case.number], installments=installments))
    promise = "promise_to_pay"
    paid = "payment_claim"
    a, b, c = "INV-132", "INV-133", "INV-134"
    common = inputs[32]
    single = {
        **common, "subject": "Re: " + a, "original_invoice": a, "thread_invoices": (),
    }
    additions = [
        (single, "Will pay tommorow.", [(a, promise)], ["2026-12-23"], None),
        (single, "Will pay the day after tomorrow.", [(a, promise)], ["2026-12-24"], None),
        (single, "We will pay soon.", [(a, promise)], [], None),
        ({**single, "invoices": single["invoices"][:2]}, "Will pay all invoices in three days.",
         [(a, promise), (b, promise)], ["2026-12-25"], None),
        (single, "Will pay all four invoices tomorrow.", [], [], None),
        (single, f"Will pay all invoices except {c} tomorrow. Thanks.",
         [(a, promise), (b, promise)], ["2026-12-23"], None),
        (single, f"Paid {a}. Will pay {b} tomorrow.", [(a, paid), (b, promise)], ["2026-12-23"], None),
        (single, "Will pay one of the remaining invoices.", [], [], None),
        (single, f"We have paid the invoice. Not {a}, I meant {b}.", [(b, paid)], [], None),
        (common, "We sent INR 50000 today. Remaining by end of January.",
         [(n, i) for n in (a, b, c) for i in (paid, promise)], ["2027-01-31"], "50000"),
    ]
    template = cases[31]
    for number, (context, body, pairs, dates, claim) in enumerate(additions, 42):
        case = replace(template, number=number, body=body)
        result.append(expectation(case, {**context, "body": body}, pairs=pairs, dates=dates,
                                  claim=claim, unresolved=number in (46, 49)))
    return result


def norm_amount(amount):
    try:
        return str(Decimal(amount).normalize()) if amount is not None else None
    except InvalidOperation:
        return amount


def score(case, analysis):
    entries = analysis["invoices"]
    pairs = {(item["invoice_no"], item["intent"]) for item in entries}
    actual_dates = {p["date"] for row in entries for p in row["promises"] if p["date"]}
    expected = {tuple(pair) for pair in case["pairs"]}
    result = {
        "invoice_intents_match": pairs == expected,
        "intent_match": {pair[1] for pair in pairs} == {pair[1] for pair in expected},
        "incorrect_pairs": sorted(pairs - expected),
        "missing_pairs": sorted(expected - pairs),
    }
    if case["id"] <= 41:
        result["heading_pairs_match"] = pairs == {tuple(pair) for pair in case["heading_pairs"]}
    if case["dates"] is not None:
        # A date must belong to the expected promise targets. Reject swapped dates.
        expected_by_invoice = {n: set(case["dates"]) for n, intent in expected if intent == "promise_to_pay"}
        actual_by_invoice = {
            row["invoice_no"]: {p["date"] for p in row["promises"] if p["date"]}
            for row in entries if row["intent"] == "promise_to_pay"
        }
        result["dates_match"] = actual_dates == set(case["dates"]) and actual_by_invoice == expected_by_invoice
    if case["claim"] is not None:
        result["claim_match"] = (
            norm_amount(case["claim"]) == norm_amount(analysis["claimed_amount"])
            and {p for p in pairs if p[1] == "payment_claim"} == {p for p in expected if p[1] == "payment_claim"}
        )
    if case["installments"] is not None:
        result["installments_match"] = pairs == expected and all(
            [(norm_amount(p["amount"]), p["date"]) for p in row["promises"]]
            == [(norm_amount(amount), due) for amount, due in case["installments"]]
            for row in entries if row["intent"] == "promise_to_pay"
        )
    if case["unresolved"] is not None:
        result["ambiguity_match"] = case["unresolved"] == any(
            part["reference_type"] == "ambiguous" for part in analysis.get("statements", [])
        )
    return result


def aggregate(expected_cases, results):
    records = [attempt for result in results for attempt in result["attempts"] if attempt.get("elapsed_ms") is not None]
    times = sorted(attempt["elapsed_ms"] for attempt in records)
    applicable = {
        "invoice_intents_match": None, "intent_match": None, "heading_pairs_match": None,
        "dates_match": "dates", "claim_match": "claim", "installments_match": "installments",
        "ambiguity_match": "unresolved",
    }
    metrics = {}
    for name, field in applicable.items():
        cases = {c["id"] for c in expected_cases if field is None or c[field] is not None}
        if name == "heading_pairs_match":
            cases.intersection_update(range(1, 42))
        metrics[name] = {
            "passed": sum(row["id"] in cases and row.get(name) is True for row in results),
            "total": len(cases),
        }
    counts = Counter(row["error_kind"] for row in results if row.get("error_kind"))
    return {
        "cases": len(results),
        "metrics": metrics,
        "wrong_invoice_intent_pairs": sum(len(row.get("incorrect_pairs", [])) for row in results),
        "errors": dict(counts),
        "requests": sum(len(row["attempts"]) for row in results),
        "retries": sum(max(0, len(row["attempts"]) - 1) for row in results),
        "median_ms": median(times) if times else None,
        "p95_ms": times[math.ceil(0.95 * len(times)) - 1] if times else None,
        "input_tokens": sum(attempt.get("input_tokens") or 0 for attempt in records),
        "output_tokens": sum(attempt.get("output_tokens") or 0 for attempt in records),
        "usage_records": sum(attempt.get("input_tokens") is not None for attempt in records),
    }


def main():
    from unittest.mock import patch

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, default=FIXTURE_DIR if FIXTURE_DIR.is_dir() else Path("/data"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--budget", type=Path, required=True, help="Shared request ledger for both runs")
    parser.add_argument("--interval", type=float, default=4)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if not math.isfinite(args.interval) or args.interval < 0:
        parser.error("Use a finite, nonnegative request interval")
    if args.output.resolve() == args.budget.resolve():
        parser.error("Use distinct paths for the report and request ledger")
    if args.output.exists() != args.resume:
        parser.error("Use --resume only with an existing report")
    expected_cases = scenarios(args.fixtures)
    identity = classifier_identity()
    adapter = gemini if identity.startswith("gemini:") else ollama
    provider, model, url, _, timeout = adapter.request_config()
    fingerprint = hashlib.sha256(json.dumps(
        [expected_cases, POLICY, SCHEMA, provider, model, url, timeout, adapter.payload(model, "")],
        sort_keys=True,
    ).encode()).hexdigest()
    report = {"fingerprint": fingerprint, "model": identity, "results": []}
    if args.resume:
        report = json.loads(args.output.read_text(encoding="utf-8"))
        if report["fingerprint"] != fingerprint:
            parser.error("Report inputs, prompt, schema or provider settings changed")
    completed = {entry["id"]: entry for entry in report["results"]}
    statement_fields = SCHEMA["properties"]["statements"]["items"]["properties"]
    validation_options = {"require_structured": True} if "scope" in statement_fields else {}
    next_request = 0.0
    original_parse = adapter.parse
    for case in expected_cases:
        entry = completed.setdefault(case["id"], {"id": case["id"], "attempts": []})
        if entry.get("done"):
            continue
        while True:
            ledger = json.loads(args.budget.read_text(encoding="utf-8")) if args.budget.exists() else []
            retry = bool(entry["attempts"])
            if len(ledger) >= 110 or (retry and sum(r["retry"] for r in ledger) >= 8):
                if retry:
                    entry["done"] = True
                    break
                raise SystemExit("Benchmark request budget exhausted")
            time.sleep(max(0, next_request - time.monotonic()))
            ledger.append({"report": str(args.output), "case": case["id"], "retry": retry})
            save(args.budget, ledger)
            attempt = {}
            entry["attempts"].append(attempt)
            report["results"] = list(completed.values())
            save(args.output, report)

            def parse_with_usage(answer):
                usage = answer.get("usageMetadata", {})
                attempt["input_tokens"] = usage.get("promptTokenCount", answer.get("prompt_eval_count"))
                attempt["output_tokens"] = usage.get("candidatesTokenCount", answer.get("eval_count"))
                return original_parse(answer)

            started = time.monotonic()
            next_request = started + args.interval
            try:
                with patch.object(adapter, "parse", side_effect=parse_with_usage):
                    _, raw = extract_reply(**case["input"])
            except ClassificationError as exc:
                attempt["error"] = str(exc)
                entry.update(error=str(exc), error_kind="request")
                transient = getattr(exc, "retryable", False) or any(
                    f"HTTP {status}" in str(exc) for status in (429, 500, 502, 503, 504)
                )
                if not retry and transient:
                    next_request = max(next_request, time.monotonic() + 10)
                else:
                    entry["done"] = True
            else:
                attempt["elapsed_ms"] = round((time.monotonic() - started) * 1000)
                entry.pop("error", None)
                entry.pop("error_kind", None)
                entry["raw"] = raw
                context = case["input"]
                try:
                    analysis = resolve_statements(
                        raw, context["body"], context["invoices"], context["original_invoice"],
                        context["thread_invoices"], **validation_options,
                    )
                    entry.update(score(case, analysis))
                except ClassificationError as exc:
                    entry.update(error=str(exc), error_kind="validation")
                entry["done"] = True
            if "elapsed_ms" not in attempt:
                attempt["elapsed_ms"] = round((time.monotonic() - started) * 1000)
            report["summary"] = aggregate(expected_cases, report["results"])
            save(args.output, report)
            if entry.get("done"):
                if entry.get("error_kind") == "request" and any(
                    f"HTTP {status}" in entry["error"] for status in (400, 401, 403, 404)
                ):
                    raise SystemExit(entry["error"])
                break
        status = entry.get("error_kind") or (
            "matched" if entry.get("invoice_intents_match") else "invoice or intent mismatch"
        )
        print(f"Case {case['id']} of {len(expected_cases)}: {status}", file=sys.stderr, flush=True)
    report["results"] = list(completed.values())
    report["summary"] = aggregate(expected_cases, report["results"])
    save(args.output, report)
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
