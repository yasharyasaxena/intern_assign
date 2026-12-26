import io
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from app.ai.classifier import ClassificationRequestError, extract_reply


def inputs(body="Will pay tomorrow."):
    return {
        "body": body,
        "subject": "Re: INV-101",
        "received_local": "2026-12-22T12:00:00+05:30",
        "invoices": [{"invoice_no": "INV-101"}],
    }


class ClassifierRequestTests(unittest.TestCase):
    def test_oversized_reply_is_not_sent(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=True), patch("app.ai.classifier.build_opener") as opener:
            with self.assertRaisesRegex(ClassificationRequestError, "input budget"):
                extract_reply(**inputs("x" * 25000 + " except INV-101"))
            opener.assert_not_called()

    def test_reports_usage_and_respects_provider_timeout(self):
        response = {"done": True, "message": {"content": "{}"}, "prompt_eval_count": 26, "eval_count": 4}
        metrics = {}
        with (
            patch.dict(os.environ, {"LLM_PROVIDER": "ollama", "LLM_OLLAMA_TIMEOUT_SECONDS": "33"}, clear=True),
            patch("app.ai.classifier.build_opener") as opener,
        ):
            opener.return_value.open.return_value = io.BytesIO(json.dumps(response).encode())
            extract_reply(**inputs(), metrics=metrics)
            self.assertEqual(opener.return_value.open.call_args.kwargs["timeout"], 33)
        self.assertEqual((metrics["input_tokens"], metrics["output_tokens"]), (26, 4))
        self.assertEqual(metrics["outcome"], "success")
        self.assertGreaterEqual(metrics["duration_ms"], 0)

    def test_http_error_policy(self):
        for code, retryable in [(429, True), (503, True), (403, False)]:
            with (
                self.subTest(code=code),
                patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=True),
                patch("app.ai.classifier.build_opener") as opener,
            ):
                opener.return_value.open.side_effect = HTTPError(
                    "http://localhost", code, "mock", {"Retry-After": "12"}, None,
                )
                with self.assertRaises(ClassificationRequestError) as raised:
                    extract_reply(**inputs())
                self.assertEqual(raised.exception.retryable, retryable)
                self.assertEqual(raised.exception.retry_after, 12)
