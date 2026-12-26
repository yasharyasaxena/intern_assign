"""Evaluate classification with customer-wide candidates and a fixed receipt date."""

import argparse
import csv
import hashlib
import json
import math
import re
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from app.ai.classifier import classifier_identity, classify_reply
from app.ai.prompts import POLICY
from app.ai.schemas import ClassificationError, SCHEMA
from app.ai.validation import validate_analysis

REFERENCE_TIME = "2026-12-22T12:00:00+05:30"
FIXTURE_DIR = Path(__file__).resolve().parents[3] / (
    "followup-agent-assignment/followup-agent-assignment"
)
HEADINGS = re.compile(r"^\s*(\d+)\.\s+\*\*(.*)\*\*\s*$", re.MULTILINE)
INVOICE_NO = re.compile(r"\bINV-\d+\b")

# p = firm promise, d = dispute, c = claimed payment, o = other.
# A promise can be recognized before its due date or allocation is known.
INTENT_LABELS = (
    "p",
    "p",
    "d",
    "c",
    "c",
    "o",
    "d",
    "p",
    "o",
    "o",
    "p",
    "c",
    "d",
    "p",
    "o",
    "d",
    "p",
    "o",
    "c",
    "o",
    "cp",
    "o",
    "d",
    "c",
    "o",
    "o",
    "o",
    "c",
    "o",
    "c",
    "p",
    "cp",
    "d",
    "o",
    "o",
    "p",
    "d",
    "p",
    "c",
    "o",
    "p",
)
INTENT_NAMES = {
    "p": "promise_to_pay",
    "d": "dispute",
    "c": "payment_claim",
    "o": "other",
}
CLAIMS = {19: "40670", 21: "200000", 32: "167610"}
PROMISE_DATES = {
    1: {"2026-12-30"},
    8: {"2026-12-25"},
    11: {"2027-01-05"},
    14: {"2026-12-23"},
    17: {"2026-12-31"},
    21: {"2026-12-31"},
    31: {"2027-01-02"},
    36: {"2026-12-24"},
    41: {"2026-12-28", "2027-01-10"},
}


@dataclass(frozen=True)
class Case:
    number: int
    body: str
    candidates: list[dict]
    expected_intents: set[str]
    invoice_numbers: set[str]

    @property
    def original(self) -> str | None:
        return next(iter(self.invoice_numbers)) if len(self.invoice_numbers) == 1 else None


def load_cases(samples: Path, invoices_csv: Path) -> list[Case]:
    with invoices_csv.open(encoding="utf-8-sig", newline="") as source:
        rows = {
            row["invoice_no"]: row for row in csv.DictReader(source)
        }
    document = samples.read_text(encoding="utf-8-sig")
    headings = list(HEADINGS.finditer(document))
    if [int(heading[1]) for heading in headings] != list(
        range(1, len(INTENT_LABELS) + 1)
    ):
        raise ValueError("Expected numbered reply samples 1 through 41")
    cases = []
    for index, (heading, expected) in enumerate(
        zip(headings, INTENT_LABELS, strict=True)
    ):
        end = (
            headings[index + 1].start() if index + 1 < len(headings) else len(document)
        )
        lines = document[heading.end() : end].splitlines()
        body = "\n".join(
            line.lstrip()[1:].lstrip()
            for line in lines
            if line.lstrip().startswith(">")
        )
        numbers = INVOICE_NO.findall(heading[2])
        if not body or not numbers:
            raise ValueError(f"Sample {heading[1]} has no reply or invoice context")
        cases.append(
            Case(
                int(heading[1]),
                body,
                [
                    {
                        "invoice_no": number,
                        "status": "CHASING",
                        "outstanding": row["amount_inr"],
                        "invoice_date": row["invoice_date"],
                        "due_date": row["due_date"],
                    }
                    for number, row in rows.items()
                    if row["customer"] == rows[numbers[0]]["customer"]
                ],
                {INTENT_NAMES[intent] for intent in expected},
                set(numbers),
            )
        )
    return cases


def grade(case: Case, prediction: dict) -> dict:
    analysis = validate_analysis(prediction, {row["invoice_no"] for row in case.candidates})
    entries = analysis["invoices"]
    intents = {entry["intent"] for entry in entries}
    result = {
        "id": case.number,
        "intents_match": intents == case.expected_intents,
        "targets_match": {entry["invoice_no"] for entry in entries}
        == case.invoice_numbers,
        "invoice_intents_match": {
            (entry["invoice_no"], entry["intent"]) for entry in entries
        } == {
            (number, intent) for number in case.invoice_numbers for intent in case.expected_intents
        },
        "expected_intents": sorted(case.expected_intents),
        "predicted_intents": sorted(intents),
    }
    if case.number in CLAIMS:
        amount = analysis["claimed_amount"]
        result["claim_amount_matches"] = amount is not None and (
            Decimal(amount) == Decimal(CLAIMS[case.number])
        )
    if case.number in PROMISE_DATES:
        dates = {
            promise["date"]
            for entry in entries
            for promise in entry["promises"]
            if promise["date"]
        }
        result["promise_dates_match"] = dates == PROMISE_DATES[case.number]
    return result


def evaluation_fingerprint(samples: Path, invoices: Path) -> str:
    digest = hashlib.sha256()
    digest.update(json.dumps([POLICY, SCHEMA, INTENT_LABELS, REFERENCE_TIME], sort_keys=True).encode())
    for file in (samples, invoices):
        digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


def completed_cases(path: Path, model: str, fingerprint: str) -> dict[int, dict]:
    report = json.loads(path.read_text(encoding="utf-8-sig"))
    if (
        not isinstance(report, dict)
        or report.get("context") != "customer-v2"
        or report.get("model") != model
        or report.get("receipt_time") != REFERENCE_TIME
    ):
        raise ValueError("Resume report must use the same model, reference time and customer-v2 context")
    if report.get("fingerprint") != fingerprint:
        raise ValueError("Resume report uses different fixtures, prompt or schema")
    cases = report.get("cases")
    if not isinstance(cases, list):
        raise ValueError("Resume report must contain a cases array")
    completed = {}
    seen = set()
    for case in cases:
        number = case.get("id") if isinstance(case, dict) else None
        if type(number) is not int or number not in range(1, len(INTENT_LABELS) + 1) or number in seen:
            raise ValueError("Resume report contains an invalid or duplicate case ID")
        seen.add(number)
        if "error" not in case:
            if not all(isinstance(case.get(field), bool) for field in (
                "intents_match", "targets_match", "invoice_intents_match",
            )):
                raise ValueError(f"Resume report case {number} is missing evaluation results")
            completed[number] = case
    return completed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    folder = FIXTURE_DIR if FIXTURE_DIR.is_dir() else Path("/data")
    parser.add_argument(
        "--samples", type=Path, default=folder / "sample_replies.md"
    )
    parser.add_argument("--invoices", type=Path, default=folder / "invoices.csv")
    parser.add_argument(
        "--case", type=int, action="append", choices=range(1, len(INTENT_LABELS) + 1),
        metavar="ID", help="Limit evaluation to this sample ID. Repeat for more cases.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--predictions",
        type=Path,
        help="Grade a JSON object mapping sample IDs to reply analyses",
    )
    mode.add_argument(
        "--live",
        action="store_true",
        help="Evaluate all 41 fixture replies using the configured Ollama or Gemini model",
    )
    parser.add_argument("--resume", type=Path, help="Reuse successful cases from an earlier live JSON report")
    parser.add_argument("--interval", type=float, default=0, help="Minimum seconds between live requests")
    args = parser.parse_args()
    if (args.resume or args.interval) and not args.live:
        parser.error("--resume and --interval require --live")
    if not math.isfinite(args.interval) or args.interval < 0:
        parser.error("--interval must be a finite nonnegative number")
    model = None
    fingerprint = None
    completed = {}
    if args.live:
        try:
            model = classifier_identity()
            fingerprint = evaluation_fingerprint(args.samples, args.invoices)
        except (ClassificationError, OSError) as exc:
            parser.error(str(exc))
        if args.resume:
            try:
                completed = completed_cases(args.resume, model, fingerprint)
            except (ValueError, OSError) as exc:
                parser.error(str(exc))
    cases = load_cases(args.samples, args.invoices)
    if args.case:
        selected = set(args.case)
        cases = [case for case in cases if case.number in selected]
    if not args.predictions and not args.live:
        print(
            json.dumps(
                {
                    "receipt_time": REFERENCE_TIME,
                    "cases": [
                        {
                            "id": case.number,
                            "candidates": case.candidates,
                            "original_invoice": case.original,
                            "expected_intents": sorted(case.expected_intents),
                        }
                        for case in cases
                    ],
                },
                indent=2,
            )
        )
        return
    predictions = (
        json.loads(args.predictions.read_text(encoding="utf-8-sig"))
        if args.predictions
        else {}
    )
    if not isinstance(predictions, dict):
        parser.error("--predictions must contain a JSON object keyed by sample ID")
    results = []
    next_request = 0.0
    for case in cases:
        if case.number in completed:
            results.append(completed[case.number])
            continue
        try:
            if args.live:
                delay = next_request - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                next_request = time.monotonic() + args.interval
                _, prediction = classify_reply(
                    body=case.body,
                    subject="",
                    received_local=REFERENCE_TIME,
                    invoices=case.candidates,
                    original_invoice=case.original,
                )
            else:
                prediction = predictions[str(case.number)]
            results.append(grade(case, prediction))
        except (KeyError, ClassificationError) as exc:
            results.append({"id": case.number, "error": str(exc)})
    names = (
        "intents_match",
        "targets_match",
        "invoice_intents_match",
        "claim_amount_matches",
        "promise_dates_match",
    )
    print(
        json.dumps(
            {
                "receipt_time": REFERENCE_TIME,
                "model": model,
                "context": "customer-v2",
                "fingerprint": fingerprint,
                "cases": results,
                "summary": {
                    name: {
                        "passed": sum(item.get(name) is True for item in results),
                        "graded": sum(name in item for item in results),
                    }
                    for name in names
                },
                "errors": sum("error" in item for item in results),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
