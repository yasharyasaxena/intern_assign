import base64
import hmac
import unittest

from app.classifier import ClassificationError, validate_analysis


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


class ClassifierTests(unittest.TestCase):
    def test_validates_mixed_intents_and_installments(self) -> None:
        result = _result("INV-121", "payment_claim", "promise_to_pay")
        self.assertEqual(validate_analysis(result, {"INV-121"}), result)

    def test_rejects_foreign_invoice_and_invalid_money(self) -> None:
        result = _result("INV-121", "payment_claim")
        with self.assertRaises(ClassificationError):
            validate_analysis(result, {"INV-122"})
        result["claimed_amount"] = "200,000"
        with self.assertRaises(ClassificationError):
            validate_analysis(result, {"INV-121"})

    def test_unusable_date_remains_unknown(self) -> None:
        result = _result("INV-121", "promise_to_pay")
        result["invoices"][0]["promises"][0]["date"] = "2027-02-31"
        normalized = validate_analysis(result, {"INV-121"})
        self.assertIsNone(normalized["invoices"][0]["promises"][0]["date"])


class InboundTests(unittest.TestCase):
    def test_signature_covers_raw_body_and_expires(self) -> None:
        from app.inbound import verify_signature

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
        from app.inbound import clean_body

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
