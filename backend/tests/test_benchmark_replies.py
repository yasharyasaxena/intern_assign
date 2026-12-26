import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.cli.benchmark_replies import aggregate, main, scenarios, score
from app.cli.evaluate_replies import FIXTURE_DIR


class BenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = FIXTURE_DIR if FIXTURE_DIR.is_dir() else Path("/data")
        cls.cases = {case["id"]: case for case in scenarios(cls.folder)}

    def test_fixture_and_synthetic_scenarios_are_distinct(self):
        self.assertEqual(list(self.cases), list(range(1, 52)))
        first_group = self.cases[32]
        self.assertIsNone(first_group["input"]["original_invoice"])
        self.assertEqual(len(first_group["input"]["thread_invoices"]), 3)
        self.assertNotEqual(self.cases[2]["pairs"], self.cases[2]["heading_pairs"])

    def test_swapped_intents_fail_even_when_all_invoice_numbers_are_present(self):
        case = self.cases[48]
        analysis = {
            "invoices": [
                {"invoice_no": "INV-132", "intent": "promise_to_pay",
                 "promises": [{"date": "2026-12-23", "amount": None}]},
                {"invoice_no": "INV-133", "intent": "payment_claim", "promises": []},
            ],
            "claimed_amount": None,
        }
        result = score(case, analysis)
        self.assertTrue(result["intent_match"])
        self.assertFalse(result["invoice_intents_match"])
        self.assertFalse(result["dates_match"])
        self.assertEqual(len(result["incorrect_pairs"]), 2)

    def test_only_applicable_cases_count_toward_detail_metrics(self):
        report = aggregate(self.cases.values(), [
            {"id": 1, "attempts": [{"elapsed_ms": 42, "input_tokens": 111, "output_tokens": 22}],
             "dates_match": True},
        ])
        self.assertEqual(report["metrics"]["dates_match"], {"passed": 1, "total": 19})
        self.assertEqual(report["metrics"]["invoice_intents_match"]["total"], 51)
        self.assertEqual(report["p95_ms"], 42)
        self.assertEqual(report["input_tokens"], 111)

    def test_shared_budget_caps_provider_calls(self):
        with TemporaryDirectory() as directory:
            budget = Path(directory) / "ledger.json"
            budget.write_text(json.dumps([{"retry": False}] * 110), encoding="utf-8")
            argv = [
                "benchmark", "--fixtures", str(self.folder), "--budget", str(budget),
                "--output", str(Path(directory) / "report.json"),
            ]
            with (
                patch.object(sys, "argv", argv),
                patch.dict("os.environ", {"LLM_PROVIDER": "ollama"}),
                patch("app.cli.benchmark_replies.extract_reply") as extract,
                self.assertRaisesRegex(SystemExit, "request budget exhausted"),
            ):
                main()
            extract.assert_not_called()
