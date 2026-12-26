import base64
import hmac
import io
import json
import os
import unittest
from unittest.mock import patch

from app.ai.classifier import classifier_identity, classify_reply
from app.ai.schemas import ClassificationError
from app.ai.validation import validate_analysis


def _result(invoice_no: str, *intents: str) -> dict:
    return {
        "invoices": [
            {
                "invoice_no": invoice_no,
                "intent": intent,
                "promises": [{"date": "2027-01-10", "amount": "remaining"}]
                if intent == "promise_to_pay"
                else [],
                "dispute_reason": None,
            }
            for intent in intents
        ],
        "claimed_amount": "200000",
        "payment_reference": None,
    }


def _provider_claim():
    return {
        "statements": [{"reference_type": "original", "invoice_numbers": ["INV-121"],
                        "intent": "payment_claim", "evidence": "Paid yesterday.",
                        "promises": [], "dispute_reason": None}],
        "claimed_amount": None, "payment_reference": None,
    }


def _structured_claim(result):
    return {**result, "statements": [{
        **result["statements"][0], "scope": "original", "expected_count": None,
        "excluded_invoice_numbers": [], "reference_value": None, "selector_evidence": None,
    }]}


class ClassifierTests(unittest.TestCase):
    promise_cases = (
        ("Will pay tomorrow.", "2027-01-01"),
        ("will pay tommorow", "2027-01-01"),
        ("I’ll pay the day after tomorrow.", "2027-01-02"),
        ("We will pay soon.", None),
    )

    @staticmethod
    def classify_promise(reply):
        return classify_reply(
            body=reply, subject="INV-103",
            received_local="2026-12-31T00:10:00+05:30",
            invoices=[{"invoice_no": "INV-103", "outstanding": "78110.00"}],
        )

    def test_promise_wording_and_local_receipt_time_reach_provider(self):
        for reply, _ in self.promise_cases:
            with self.subTest(reply=reply), patch.dict(os.environ, {"LLM_PROVIDER": "ollama"}, clear=True), patch(
                "app.ai.classifier.build_opener"
            ) as opener:
                opener.return_value.open.side_effect = TimeoutError
                with self.assertRaisesRegex(ClassificationError, "request could not be completed"):
                    self.classify_promise(reply)
                request = opener.return_value.open.call_args.args[0]
                contents = json.loads(json.loads(request.data)["messages"][-1]["content"])
                self.assertEqual(contents["reply"], reply)
                self.assertEqual(contents["receipt_time_asia_kolkata"], "2026-12-31T00:10:00+05:30")
                self.assertEqual(contents["original_invoice"], "INV-103")

    @unittest.skipUnless(os.getenv("LIVE_PROMISE_TESTS") == "1", "requires a configured model")
    def test_live_promise_dates(self):
        for reply, expected in self.promise_cases:
            with self.subTest(reply=reply):
                _, result = self.classify_promise(reply)
                entry, = result["invoices"]
                self.assertEqual(entry["invoice_no"], "INV-103")
                self.assertEqual(entry["intent"], "promise_to_pay")
                self.assertEqual(entry["promises"], [{"amount": None, "date": expected}])

    @patch("app.ai.classifier._provider_request", side_effect=ClassificationError("provider called"))
    def test_conditional_or_multi_invoice_reply_still_uses_provider(self, provider) -> None:
        examples = (
            ("Will pay tomorrow if the manager approves.", [{"invoice_no": "INV-103"}]),
            ("Will pay tomorrow?", [{"invoice_no": "INV-103"}]),
            ("Will pay tomorrow.", [{"invoice_no": "INV-103"}, {"invoice_no": "INV-104"}]),
        )
        for reply, invoices in examples:
            with self.subTest(reply=reply, invoices=invoices), self.assertRaisesRegex(
                ClassificationError, "provider called",
            ):
                classify_reply(
                    body=reply, subject="", received_local="2026-12-24T12:00:00+05:30",
                    invoices=invoices,
                )
        self.assertEqual(provider.call_count, len(examples))

    @staticmethod
    def classify():
        return classify_reply(
            body="Paid yesterday.", subject="INV-121",
            received_local="2026-12-22T12:00:00+05:30",
            invoices=[{"invoice_no": "INV-121", "outstanding": "200000.00"}],
        )

    def test_ollama_requests_a_schema_without_requiring_cloud_credentials(self) -> None:
        result = _provider_claim()
        response = {
            "done": True, "done_reason": "stop",
            "message": {"content": json.dumps(_structured_claim(result))},
        }
        with (
            patch.dict(os.environ, {"LLM_PROVIDER": "ollama", "OLLAMA_MODEL": "qwen2.5:7b"}, clear=True),
            patch("app.ai.classifier.build_opener") as opener,
        ):
            opener.return_value.open.return_value = io.BytesIO(json.dumps(response).encode())
            model, analysis = self.classify()
            self.assertEqual(model, "ollama:qwen2.5:7b")
            self.assertEqual(analysis["statements"], result["statements"])
            self.assertEqual(analysis["invoices"][0]["invoice_no"], "INV-121")
            request = opener.return_value.open.call_args.args[0]
            payload = json.loads(request.data)
            self.assertEqual(request.full_url, "http://127.0.0.1:11434/api/chat")
            self.assertFalse(payload["stream"])
            self.assertFalse(payload["think"])
            self.assertEqual(payload["format"]["type"], "object")

    def test_gemini_is_the_default_provider(self) -> None:
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=True):
            self.assertEqual(classifier_identity(), "gemini:gemini-3.5-flash-lite")

    def test_gemini_uses_native_api_and_ignores_thought_parts(self) -> None:
        result = _provider_claim()
        response = {"candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"thought": True, "text": "ignored"}, {"text": json.dumps(_structured_claim(result))},
        ]}}]}
        with (
            patch.dict(os.environ, {
                "LLM_PROVIDER": "gemini", "GEMINI_API_KEY": "test-key",
                "GEMINI_MODEL": "gemini-3.1-flash-lite",
            }, clear=True),
            patch("app.ai.classifier.build_opener") as opener,
        ):
            opener.return_value.open.return_value = io.BytesIO(json.dumps(response).encode())
            model, analysis = self.classify()
            self.assertEqual(model, "gemini:gemini-3.1-flash-lite")
            self.assertEqual(analysis["statements"], result["statements"])
            self.assertEqual(analysis["invoices"][0]["invoice_no"], "INV-121")
            request = opener.return_value.open.call_args.args[0]
            self.assertTrue(request.full_url.endswith("/gemini-3.1-flash-lite:generateContent"))
            self.assertEqual(request.get_header("X-goog-api-key"), "test-key")
            generation = json.loads(request.data)["generationConfig"]
            self.assertEqual(generation["responseMimeType"], "application/json")
            self.assertIn("responseJsonSchema", generation)

    def test_gemini_without_key_fails_before_calling_provider(self) -> None:
        with (
            patch.dict(os.environ, {"LLM_PROVIDER": "gemini"}, clear=True),
            patch("app.ai.classifier.build_opener") as opener,
            self.assertRaisesRegex(ClassificationError, "GEMINI_API_KEY"),
        ):
            self.classify()
        opener.assert_not_called()

    def test_unknown_provider_is_rejected(self) -> None:
        with patch.dict(os.environ, {"LLM_PROVIDER": "unavailable"}, clear=True):
            with self.assertRaisesRegex(ClassificationError, "ollama or gemini"):
                classifier_identity()

    def test_validates_mixed_intents_and_installments(self) -> None:
        result = _result("INV-121", "payment_claim", "promise_to_pay")
        self.assertEqual(validate_analysis(result, {"INV-121"}), result)

    def test_rejects_foreign_invoice_and_invalid_money(self) -> None:
        result = _result("INV-121", "payment_claim")
        with self.assertRaises(ClassificationError):
            validate_analysis(result, {"INV-122"})
        result["claimed_amount"] = "200,00"
        with self.assertRaises(ClassificationError):
            validate_analysis(result, {"INV-121"})

    def test_normalizes_grouped_amounts(self) -> None:
        for formatted in ("200,000", "2,00,000"):
            with self.subTest(formatted=formatted):
                result = _result("INV-121", "payment_claim", "promise_to_pay")
                result["claimed_amount"] = formatted
                result["invoices"][1]["promises"][0]["amount"] = "20,000"
                normalized = validate_analysis(result, {"INV-121"})
                self.assertEqual(normalized["claimed_amount"], "200000")
                self.assertEqual(normalized["invoices"][1]["promises"][0]["amount"], "20000")

    def test_unusable_date_remains_unknown(self) -> None:
        result = _result("INV-121", "promise_to_pay")
        result["invoices"][0]["promises"][0]["date"] = "2027-02-31"
        normalized = validate_analysis(result, {"INV-121"})
        self.assertIsNone(normalized["invoices"][0]["promises"][0]["date"])


class InboundTests(unittest.TestCase):
    def test_signature_covers_raw_body_and_expires(self) -> None:
        from app.email.inbound.receiving import verify_signature

        key = bytes(range(32))
        secret = "whsec_" + base64.b64encode(key).decode()
        body = b'{"type": "email.received"}'
        signed = b"msg_demo.1730000000." + body
        signature = (
            "v1," + base64.b64encode(hmac.digest(key, signed, "sha256")).decode()
        )
        self.assertTrue(
            verify_signature(
                body,
                "msg_demo",
                "1730000000",
                signature,
                secret,
                1730000001,
            )
        )
        self.assertFalse(
            verify_signature(
                body + b" ",
                "msg_demo",
                "1730000000",
                signature,
                secret,
                1730000001,
            )
        )
        self.assertFalse(
            verify_signature(
                body,
                "msg_demo",
                "1730000000",
                signature,
                secret,
                1730000301,
            )
        )

    def test_strips_quoted_playbook_copy(self) -> None:
        from app.email.inbound.matching import clean_body

        self.assertEqual(
            clean_body("Payment done.\n\nOn Tue 12 Dec wrote:\n> Please pay.", None),
            "Payment done.",
        )
        self.assertEqual(
            clean_body(
                None, "<p>Payment done.</p><blockquote>Please pay.</blockquote>"
            ),
            "Payment done.",
        )
