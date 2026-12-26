"""Replay simulated invoices and replies in memory. Only --live calls an AI provider."""

import argparse
import hashlib
import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from sqlalchemy import JSON, MetaData, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.ai.classifier import classifier_identity, extract_reply
from app.ai.prompts import POLICY
from app.ai.references import resolve_statements
from app.ai.schemas import ClassificationError, SCHEMA
from app.cli.evaluate_replies import CLAIMS, FIXTURE_DIR, PROMISE_DATES, REFERENCE_TIME, grade, load_cases
from app.cli.import_invoices import _read_csv
from app.core.config import DeliveryConfig
from app.email.inbound.matching import _safe_match, clean_body
from app.email.outbound.jobs import _make_job
from app.email.outbound.playbook import Playbook
from app.models import Base, Customer, Invoice, InvoiceStatus


def simulate(folder: Path, group_subjects=False):
    rows, contacts = _read_csv(folder / "invoices.csv")
    cases = load_cases(folder / "sample_replies.md", folder / "invoices.csv")
    plan = Playbook.load(folder / "playbook.json", 60, 1)
    domain = "simulation.invalid"
    inboxes = {name: f"customer-{i}@{domain}" for i, name in enumerate(contacts)}
    config = DeliveryConfig(f"agent@{domain}", domain, "", inboxes, 100, 2, plan)
    # Adapt only the throwaway schema. No production connection, settings or mail transport.
    engine = create_engine("sqlite://")
    metadata = MetaData()
    for table in Base.metadata.sorted_tables:
        clone = table.to_metadata(metadata)
        for column in clone.columns:
            if isinstance(column.type, JSONB):
                column.type = JSON()
    metadata.create_all(engine)
    inputs, reminders = {}, {}
    try:
        with Session(engine) as session:
            customers = {
                name: Customer(name=name, contact_name=contact, contact_email=email)
                for name, (contact, email) in contacts.items()
            }
            session.add_all(customers.values())
            session.flush()
            for row in rows:
                invoice = Invoice(
                    customer_id=customers[row.customer].id, invoice_no=row.invoice_no,
                    invoice_date=row.invoice_date, due_date=row.due_date, amount_inr=row.amount_inr,
                    chase_cycle=1, status=InvoiceStatus.CHASING,
                )
                session.add(invoice)
                session.flush()
                job = _make_job(session, invoice, config, plan, datetime.fromisoformat(REFERENCE_TIME))
                if not job:
                    raise ValueError(f"Could not render {row.invoice_no}")
                reminders[row.invoice_no] = job.payload
            for case in cases:
                original = min(case.invoice_numbers)
                mail = reminders[original]
                subject, recipients = "Re: " + mail["subject"], mail["reply_to"]
                if group_subjects and len(case.invoice_numbers) > 1:
                    subject = "Re: Outstanding invoices " + ", ".join(sorted(case.invoice_numbers))
                    recipients = [f"accounts@{domain}"]
                    original = None
                body = clean_body(case.body + "\n\nOn Tue, Accounts wrote:\n> " + mail["text"], None)
                match, reason = _safe_match(
                    session, mail["to"][0], recipients, {}, subject, body,
                    inboxes=inboxes, inbound_domain=domain,
                )
                if (not match or match.original != original or body != case.body
                        or {i.invoice_no for i in match.candidates} != {r["invoice_no"] for r in case.candidates}
                        or (original is None and set(match.thread) != case.invoice_numbers)):
                    raise ValueError(f"Case {case.number}: {reason or 'unexpected matching or cleaning result'}")
                inputs[case.number] = dict(subject=subject, body=body, received_local=REFERENCE_TIME,
                                           **match.classifier_context())
    finally:
        engine.dispose()
    return cases, inputs, {"customers": len(contacts), "reminders": len(reminders), "matched": len(inputs)}


def score(case, context, raw):
    """Keep provider and validated scores separate, including rejected predictions."""
    statements = raw.get("statements") if isinstance(raw, dict) else None
    if not isinstance(statements, list):
        return {"error": "Invalid provider statements"}
    try:
        intents = {part["intent"] for part in statements}
        targets = {number for part in statements for number in part["invoice_numbers"]}
    except (KeyError, TypeError):
        return {"error": "Malformed provider statements"}
    result = {"raw_intents_match": intents == case.expected_intents,
              "raw_targets_match": targets == case.invoice_numbers}
    try:
        analysis = resolve_statements(raw, context["body"], context["invoices"],
                                      context["original_invoice"], context["thread_invoices"])
        result.update(grade(case, analysis))
    except ClassificationError as exc:
        return {**result, "error": str(exc)}
    actual = {item["invoice_no"] for item in analysis["invoices"]}
    # Case 2 says "along with the other one". The heading identifies the thread only.
    reviewed = {"INV-101", "INV-102"} if case.number == 2 else case.invoice_numbers
    result.update(analysis=analysis, predicted_targets=sorted(actual),
                  combined_match=result["intents_match"] and result["targets_match"],
                  reviewed_combined_match=result["intents_match"] and actual == reviewed)
    return result


def summary(cases, results):
    metrics = ("raw_intents_match", "raw_targets_match", "intents_match", "targets_match",
               "combined_match", "reviewed_combined_match", "promise_dates_match", "claim_amount_matches")
    scores = {}
    for key in metrics:
        eligible = {"promise_dates_match": PROMISE_DATES, "claim_amount_matches": CLAIMS}.get(key)
        ids = [c.number for c in cases if eligible is None or c.number in eligible]
        passed = sum(results.get(n, {}).get(key) is True for n in ids)
        scores[key] = {"passed": passed, "total": len(ids),
                       "percent": round(100 * passed / len(ids), 1) if ids else None}
    return scores


def save(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
        f.write("\n")
    temporary = Path(f.name)
    try:
        for attempt in range(6):
            try:
                temporary.replace(path)
                break
            except PermissionError:
                # Windows readers can briefly prevent the destination from being replaced.
                if attempt == 5:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, default=FIXTURE_DIR if FIXTURE_DIR.is_dir() else Path("/data"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--replay", type=Path, help="Revalidate saved raw statements offline")
    mode.add_argument("--live", action="store_true", help="Call the configured Gemini or Ollama provider")
    parser.add_argument("--group-subjects", action="store_true", help="Use group subjects for multi-invoice headings")
    parser.add_argument("--case", type=int, action="append", choices=range(1, 42), metavar="ID")
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--output", type=Path, required=True, help="New JSON report path")
    parser.add_argument("--resume", action="store_true", help="Resume the report at --output, retrying API failures")
    args = parser.parse_args()
    if not math.isfinite(args.interval) or args.interval < 0:
        parser.error("Use a nonnegative request interval")
    if args.output.suffix.lower() != ".json" or args.output.exists() != args.resume:
        parser.error("Choose a new .json path, or --resume an existing simulation report")
    cases, inputs, counts = simulate(args.fixtures, args.group_subjects)
    cases = [c for c in cases if not args.case or c.number in args.case]
    prior = json.loads(args.replay.read_text(encoding="utf-8")) if args.replay else {}
    model = classifier_identity() if args.live else prior.get("model")
    fingerprint = hashlib.sha256(json.dumps([inputs, POLICY, SCHEMA], sort_keys=True).encode()).hexdigest()
    header = dict(format="simulation-v1", model=model, receipt_time=REFERENCE_TIME, fingerprint=fingerprint,
                  grouped_subjects=args.group_subjects, selected=[c.number for c in cases], simulation=counts)
    saved = {}
    if args.replay:
        if not model or any(prior.get(k) != v for k, v in header.items()):
            parser.error("Replay needs a matching live report, inputs, prompt and selection")
        saved = {item["id"]: item for item in prior["cases"]}
        if any("raw" not in saved.get(n, {}) for n in header["selected"]):
            parser.error("Resume the provider run to collect all raw responses before replay")
        header["replayed_from"] = args.replay.name
    results = {}
    if args.resume:
        previous = json.loads(args.output.read_text(encoding="utf-8"))
        if not isinstance(previous, dict) or any(previous.get(k) != v for k, v in header.items()):
            parser.error("Report settings, fixtures or prompt differ")
        results = {item["id"]: item for item in previous["cases"]}
    next_request = 0.0
    for case in cases:
        n, context = case.number, inputs[case.number]
        if n in results and not results[n].get("request_error"):
            continue
        entry = {"id": n, "input": context, "expected_targets": sorted(case.invoice_numbers),
                 "expected_intents": sorted(case.expected_intents)}
        results[n] = entry
        if args.replay:
            entry.update(source=saved[n]["source"], raw=saved[n]["raw"])
            entry.update(score(case, context, entry["raw"]))
        elif args.live:
            for attempt in range(3):
                time.sleep(max(0, next_request - time.monotonic()))
                next_request = time.monotonic() + args.interval
                try:
                    source, raw = extract_reply(**context)
                except ClassificationError as exc:
                    error = str(exc)
                    entry.setdefault("request_failures", []).append(error)
                    if attempt < 2 and ("HTTP 503" in error or "HTTP 429" in error):
                        next_request = max(next_request, time.monotonic() + 10 * (attempt + 1))
                        continue
                    entry["request_error"] = error
                else:
                    entry.update(source=source, raw=raw)
                    entry.update(score(case, context, raw))
                break
        report = {**header, "cases": [results[k] for k in sorted(results)]}
        if model:
            report["summary"] = summary(cases, results)
            report["failed_requests"] = [k for k, r in results.items() if r.get("request_error")]
            report["validation_errors"] = [k for k, r in results.items() if r.get("error")]
        save(args.output, report)
        print(f"Saved case {n}: {entry.get('request_error') or entry.get('error') or 'OK'}",
              file=sys.stderr, flush=True)
        if entry.get("request_error"):
            raise SystemExit("Provider unavailable. Resume this report with --resume.")
    print(json.dumps(summary(cases, results) if model else counts, indent=2))


if __name__ == "__main__":
    main()
