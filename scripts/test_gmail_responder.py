import base64
import sqlite3
import unittest
from email import message_from_bytes
from types import SimpleNamespace
from unittest.mock import patch

import gmail_responder as gmail


class ResponderTests(unittest.TestCase):
    def setUp(self):
        output = patch("builtins.print")
        output.start()
        self.addCleanup(output.stop)
        self.args = SimpleNamespace(sender="demo@test.local", inbox="control@test.local",
                                    domain="in.test.local", since=100, send=True)
        self.target = "invoice-" + "a" * 32 + "@in.test.local"
        self.headers = {
            "From": "Demo <demo@test.local>", "To": self.args.inbox,
            "Subject": "Payment reminder: INV-101", "Reply-To": self.target,
            "Message-ID": "<123@test.local>",
        }
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE replies (key TEXT PRIMARY KEY, status TEXT)")

    def message(self):
        return {"threadId": "thread", "id": "id", "internalDate": "100000", "payload": {
            "headers": [{"name": k, "value": v} for k, v in self.headers.items()]}}

    def run_demo(self, *messages):
        with patch.object(gmail, "reminders", return_value=messages):
            gmail.run_once(None, self.args, gmail.DEMO, self.db)

    @patch.object(gmail, "request")
    def test_preview_send_and_restart(self, request):
        self.headers["Reply-To"] = f"Accounts <{self.target}>"
        self.args.send = False
        self.run_demo(self.message())
        request.assert_not_called()
        self.args.send = True
        self.run_demo(self.message())
        self.run_demo(self.message())
        request.assert_called_once()
        payload = request.call_args.kwargs["json"]
        self.assertEqual(payload["threadId"], "thread")
        mail = message_from_bytes(base64.urlsafe_b64decode(payload["raw"]))
        self.assertEqual(mail["To"], self.target)
        self.assertEqual(mail["From"], self.args.inbox)
        self.assertEqual(mail["In-Reply-To"], self.headers["Message-ID"])
        self.assertEqual(mail["References"], self.headers["Message-ID"])
        self.assertEqual(mail["Subject"], self.headers["Subject"])
        self.assertEqual(mail.get_payload().strip(), gmail.DEMO["INV-101"])

    @patch.object(gmail, "request", side_effect=TimeoutError)
    def test_uncertain_send_is_not_retried(self, request):
        with self.assertRaises(TimeoutError):
            self.run_demo(self.message())
        self.run_demo(self.message())
        request.assert_called_once()

    @patch.object(gmail, "request")
    def test_skips(self, request):
        for key, value in [
            ("To", "other@test.local"), ("From", "other@test.local"),
            ("Reply-To", self.target + ".evil"), ("Reply-To", "invoice-abc@in.test.local"),
            ("Reply-To", self.target + ", other@test.local"),
            ("Message-ID", ""), ("Subject", "Payment reminder: INV-102"),
            ("Subject", "Payment reminder: INV-999"), ("Subject", "Following up: INV-101"),
        ]:
            with patch.dict(self.headers, {key: value}):
                self.run_demo(self.message())
        self.run_demo(dict(self.message(), internalDate="99999"))
        self.run_demo(self.message(), dict(self.message(), id="second"))
        request.assert_not_called()

    def test_wrong_account(self):
        with patch("sys.argv", ["script", "--sender", self.args.sender, "--inbox", self.args.inbox,
                                "--domain", self.args.domain, "--since", "100", "--send"]), \
             patch("sys.stderr"), patch.object(gmail, "authorize"), \
             patch.object(gmail, "request", return_value={"emailAddress": "wrong@test.local"}), \
             patch.object(gmail, "run_once") as run, self.assertRaises(SystemExit):
            gmail.main()
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
