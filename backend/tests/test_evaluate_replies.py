import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.cli.evaluate_replies import (
    FIXTURE_DIR, REFERENCE_TIME, completed_cases, evaluation_fingerprint, grade, load_cases, main,
)


class ResumeTests(unittest.TestCase):
    def test_resume_reuses_completed_cases_and_paces_remaining_requests(self):
        model = "gemini:fixture"
        fixtures = FIXTURE_DIR if FIXTURE_DIR.is_dir() else Path("/data")
        saved = {"id": 1, "intents_match": True, "targets_match": True, "invoice_intents_match": True}
        report = {
            "model": model, "context": "customer-v2",
            "fingerprint": evaluation_fingerprint(fixtures / "sample_replies.md", fixtures / "invoices.csv"),
            "receipt_time": REFERENCE_TIME,
            "cases": [saved, {"id": 3, "error": "HTTP 429"}],
        }
        result = {
            "invoices": [{
                "invoice_no": "INV-103", "intent": "dispute", "promises": [],
                "dispute_reason": "Goods damaged",
            }],
            "claimed_amount": None,
            "payment_reference": None,
        }
        with TemporaryDirectory() as directory:
            saved_report = Path(directory) / "run.json"
            saved_report.write_text(json.dumps(report), encoding="utf-8")
            argv = [
                "evaluate_replies", "--live", "--resume", str(saved_report),
                "--case", "1", "--case", "3", "--case", "4", "--interval", "15",
                "--samples", str(fixtures / "sample_replies.md"),
                "--invoices", str(fixtures / "invoices.csv"),
            ]
            output = io.StringIO()
            with (
                patch.object(sys, "argv", argv),
                patch("app.cli.evaluate_replies.classifier_identity", return_value=model),
                patch("app.cli.evaluate_replies.classify_reply", return_value=(model, result)) as classify,
                patch("app.cli.evaluate_replies.time.monotonic", side_effect=[100, 100, 101, 115]),
                patch("app.cli.evaluate_replies.time.sleep") as sleep,
                redirect_stdout(output),
            ):
                main()
            self.assertEqual(classify.call_count, 2)
            self.assertEqual(classify.call_args.kwargs["invoices"][0]["invoice_no"], "INV-103")
            sleep.assert_called_once_with(14)
            merged = json.loads(output.getvalue())
            self.assertEqual(merged["cases"][0], saved)
            self.assertEqual(merged["summary"]["intents_match"], {"passed": 2, "graded": 3})
            self.assertEqual(merged["errors"], 0)

    def test_resume_refuses_results_from_another_model(self):
        with TemporaryDirectory() as directory:
            report = Path(directory) / "run.json"
            report.write_text(json.dumps({
                "model": "ollama:fixture", "receipt_time": REFERENCE_TIME, "cases": [],
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "same model"):
                completed_cases(report, "gemini:fixture", "fingerprint")

    def test_resume_refuses_results_with_different_fixtures_or_prompt(self):
        with TemporaryDirectory() as directory:
            report = Path(directory) / "run.json"
            report.write_text(json.dumps({
                "model": "gemini:fixture", "context": "customer-v2", "receipt_time": REFERENCE_TIME,
                "fingerprint": "old-fingerprint", "cases": [],
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "different fixtures, prompt or schema"):
                completed_cases(report, "gemini:fixture", "new-fingerprint")

    def test_customer_wide_candidates_do_not_leak_expected_targets(self):
        folder = FIXTURE_DIR if FIXTURE_DIR.is_dir() else Path("/data")
        case = load_cases(folder / "sample_replies.md", folder / "invoices.csv")[0]
        self.assertEqual({row["invoice_no"] for row in case.candidates}, {"INV-101", "INV-102"})
        self.assertEqual(case.invoice_numbers, {"INV-101"})
        prediction = {"invoices": [{"invoice_no": "INV-102", "intent": "promise_to_pay",
                                     "promises": [], "dispute_reason": None}]}
        self.assertFalse(grade(case, prediction)["targets_match"])
