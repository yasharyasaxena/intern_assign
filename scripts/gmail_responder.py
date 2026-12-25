# /// script
# requires-python = ">=3.11"
# dependencies = ["google-auth-oauthlib>=1.2,<2"]
# ///
"""Reply to controlled first reminders. See scripts/GMAIL.md for OAuth setup."""

import argparse
import base64
import hashlib
import json
import re
import sqlite3
import time
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import getaddresses
from pathlib import Path


STATE = Path(__file__).resolve().parents[1] / ".tools" / "gmail"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly",
          "https://www.googleapis.com/auth/gmail.send"]
DEMO = {
    "INV-101": "Will pay tomorrow.",
    "INV-102": None,
    "INV-103": "Two coils were damaged. We dispute INV-103. Please issue a credit note.",
    "INV-104": "Payment done yesterday via NEFT. UTR: HDFCN52026122104471. Please check.",
}


def authorize():
    from google.auth.transport.requests import AuthorizedSession, Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    token = STATE / "token.json"
    if token.exists():
        credentials = Credentials.from_authorized_user_file(str(token), SCOPES)
        if not credentials.valid:
            credentials.refresh(Request())
    else:
        flow = InstalledAppFlow.from_client_secrets_file(str(STATE / "client.json"), SCOPES)
        credentials = flow.run_local_server(host="127.0.0.1", port=0, timeout_seconds=180)
    token.touch(mode=0o600)
    token.write_text(credentials.to_json(), encoding="utf-8")
    return AuthorizedSession(credentials)


def request(session, path, **kwargs):
    method = "POST" if "json" in kwargs else "GET"
    response = session.request(method, API + path, timeout=30, allow_redirects=False, **kwargs)
    if response.status_code != 200:
        raise RuntimeError(f"Gmail returned HTTP {response.status_code} for {method} {path}")
    return response.json()


def reminders(session, args):
    query = f'from:{args.sender} to:{args.inbox} after:{args.since - 1} subject:"Payment reminder"'
    page = None
    while True:
        result = request(session, "/messages", params={"q": query, "pageToken": page})
        for item in result.get("messages", []):
            yield request(session, "/messages/" + item["id"], params={
                "format": "metadata",
                "metadataHeaders": ["From", "To", "Subject", "Reply-To", "Message-ID"],
            })
        page = result.get("nextPageToken")
        if not page:
            return


def candidate(message, args):
    if int(message["internalDate"]) < args.since * 1000:
        return None
    headers = {}
    for header in message["payload"].get("headers", []):
        name = header["name"].lower()
        if name in headers:
            return None
        headers[name] = header["value"]
    for key, expected in (("from", args.sender), ("to", args.inbox)):
        addresses = getaddresses([headers.get(key, "")])
        if [addr.lower() for _, addr in addresses] != [expected]:
            return None
    recipients = getaddresses([headers.get("reply-to", "")])
    if len(recipients) != 1:
        return None
    target = recipients[0][1].lower()
    if not re.fullmatch(r"invoice-[a-f0-9]{32}@" + re.escape(args.domain), target):
        return None
    subject = headers.get("subject", "")
    match = re.fullmatch(r"Payment reminder: (INV-[0-9]+)", subject)
    parent = headers.get("message-id", "")
    if not match or not re.fullmatch(r"<[^<>\s]+@[^<>\s]+>", parent):
        return None
    return match[1], target, subject, parent


def run_once(session, args, scenario, db):
    # Collect before sending so two different runs in the time window fail closed.
    matched = {}
    for message in reminders(session, args):
        details = candidate(message, args)
        if details and details[0] in scenario:
            matched.setdefault(details[0], {})[message["id"]] = (message["threadId"], details)
    for invoice, body in scenario.items():
        if not body:
            print(invoice, "intentionally unanswered")
            continue
        choices = matched.get(invoice, {})
        if len(choices) != 1:
            print(invoice, "no match" if not choices else "ambiguous, skipped")
            continue
        thread, (_, target, subject, parent) = next(iter(choices.values()))
        key = hashlib.sha256(f"{args.inbox}:{target}".encode()).hexdigest()
        existing = db.execute("SELECT status FROM replies WHERE key = ?", (key,)).fetchone()
        if existing:
            print(invoice, existing[0], "skipped")
            continue
        if not args.send:
            print(invoice, "would reply:", body)
            continue
        reply = EmailMessage(policy=SMTP)
        reply["From"], reply["To"], reply["Subject"] = args.inbox, target, subject
        reply["In-Reply-To"] = reply["References"] = parent
        reply.set_content(body)
        raw = base64.urlsafe_b64encode(reply.as_bytes()).decode("ascii")
        # Commit first. A timeout can mean Gmail already accepted the send.
        with db:
            if not db.execute("INSERT OR IGNORE INTO replies VALUES (?, 'unconfirmed')", (key,)).rowcount:
                continue
        request(session, "/messages/send", json={"threadId": thread, "raw": raw})
        with db:
            db.execute("UPDATE replies SET status = 'sent' WHERE key = ?", (key,))
        print(invoice, "sent")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inbox", type=str.lower, required=True)
    parser.add_argument("--sender", type=str.lower, required=True)
    parser.add_argument("--domain", type=str.lower, required=True)
    parser.add_argument("--since", type=int, required=True, help="Unix seconds before Start chasing")
    parser.add_argument("--scenario", type=Path, help="JSON invoice to reply text or null")
    parser.add_argument("--send", action="store_true", help="Send real replies (default preview)")
    parser.add_argument("--watch-seconds", type=int, default=0)
    args = parser.parse_args()
    if not all(re.fullmatch(r"[a-z0-9._+-]+@[a-z0-9.-]+", a) for a in [args.inbox, args.sender]):
        parser.error("Use bare inbox and sender addresses.")
    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]+", args.domain):
        parser.error("Use the bare inbound domain.")
    if not 0 < args.since <= time.time() or not 0 <= args.watch_seconds <= 3600:
        parser.error("Use a past Unix timestamp and a watch duration of 0 to 3600 seconds.")
    scenario = json.loads(args.scenario.read_text("utf-8-sig")) if args.scenario else DEMO
    if not isinstance(scenario, dict) or not scenario or any(
        not re.fullmatch(r"INV-[0-9]+", number)
        or (body is not None and (not isinstance(body, str) or not body.strip()))
        for number, body in scenario.items()
    ):
        parser.error("Expected invoice numbers mapped to nonempty text or null.")

    with authorize() as session:
        if request(session, "/profile")["emailAddress"].lower() != args.inbox:
            parser.error("Signed-in Gmail account differs from --inbox.")
        db = sqlite3.connect(STATE / "replies.sqlite")
        db.execute("CREATE TABLE IF NOT EXISTS replies (key TEXT PRIMARY KEY, status TEXT)")
        end = time.monotonic() + args.watch_seconds
        while True:
            run_once(session, args, scenario, db)
            remaining = end - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(10, remaining))
        db.close()


if __name__ == "__main__":
    main()
