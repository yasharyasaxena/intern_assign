import io
import json
import sys
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.ai.schemas import ClassificationError
from app.cli.evaluate_replies import FIXTURE_DIR
from app.cli.simulate_emails import main, save, simulate, score


class SimulationTests(unittest.TestCase):
    def test_report_write_retries_temporary_destination_lock(self):
        replace = Path.replace
        attempts = 0

        def replace_after_unlock(source, target):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise PermissionError("destination is open")
            return replace(source, target)

        with TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            with patch.object(Path, "replace", replace_after_unlock), patch("app.cli.simulate_emails.time.sleep"):
                save(path, {"result": "ok"})
            self.assertEqual(json.loads(path.read_text()), {"result": "ok"})
            self.assertEqual(attempts, 2)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_threads_use_actual_candidates_without_live_connections(self):
        folder = FIXTURE_DIR if FIXTURE_DIR.is_dir() else Path("/data")
        with patch("app.core.database.get_engine", side_effect=AssertionError), \
             patch("app.email.outbound.delivery._send", side_effect=AssertionError):
            cases, inputs, counts = simulate(folder)
            _, grouped, _ = simulate(folder, group_subjects=True)
        self.assertEqual(counts, {"customers": 20, "reminders": 43, "matched": 41})
        self.assertEqual(inputs[32]["original_invoice"], "INV-132")
        self.assertFalse(inputs[32]["thread_invoices"])
        self.assertEqual(grouped[32]["thread_invoices"], ("INV-132", "INV-133", "INV-134"))
        self.assertIsNone(grouped[32]["original_invoice"])
        case = cases[1]
        self.assertEqual(inputs[2]["body"], case.body)
        self.assertEqual(len(inputs[2]["invoices"]), 2)
        result = score(case, inputs[2], {"statements": [{
            "intent": "promise_to_pay", "evidence": case.body,
            "reference_type": "group", "invoice_numbers": ["INV-101", "INV-102"],
            "promises": [], "dispute_reason": None,
        }]})
        self.assertFalse(result["combined_match"])
        self.assertTrue(result["reviewed_combined_match"])

    def test_resume_retries_only_unavailable_requests_and_preserves_predictions(self):
        with TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            path = Path(tmp) / "run.json"
            args = ["simulate", "--output", str(path), "--case", "1", "--case", "2",
                    "--interval", "0", "--live"]
            response = ("gemini:test", {"statements": []})
            with patch.object(sys, "argv", args), \
                 patch("app.cli.simulate_emails.classifier_identity", return_value="gemini:test"), \
                 patch("app.cli.simulate_emails.extract_reply", side_effect=[
                     response, ClassificationError("unavailable"), response
                 ]) as provider:
                with self.assertRaises(SystemExit):
                    main()
                report = json.loads(path.read_text())
                self.assertEqual(report["failed_requests"], [2])
                self.assertEqual(report["validation_errors"], [1])
                args.append("--resume")
                main()
                report = json.loads(path.read_text())
                self.assertEqual(provider.call_count, 3)
                self.assertEqual(report["validation_errors"], [1, 2])
                self.assertEqual(report["failed_requests"], [])
                self.assertEqual(report["summary"]["combined_match"]["total"], 2)
                replay = Path(tmp) / "replay.json"
                args[:] = ["simulate", "--output", str(replay), "--case", "1", "--case", "2",
                           "--replay", str(path)]
                main()
                self.assertEqual(provider.call_count, 3)
                self.assertEqual(json.loads(replay.read_text())["summary"], report["summary"])
