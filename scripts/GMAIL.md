# Automate the live Gmail demo

Use a dedicated Gmail account you control. Follow [the live setup](../RUN_GUIDE.md#3-configure-live-email-and-multiple-inboxes), mapping all demo customers to that same primary Gmail address. Use a fresh project, working Resend webhook and your own inbound domain. Wait to click **Start chasing** until you record the start time below.

## One-time setup

From the repository root in PowerShell, with [uv](https://docs.astral.sh/uv/getting-started/installation/) installed, create the ignored credentials folder.

```powershell
New-Item -ItemType Directory -Force .tools/gmail
uv run scripts/gmail_responder.py --help
```

Follow the [Google Gmail API Python quickstart](https://developers.google.com/workspace/gmail/api/quickstart/python) through creating a **Desktop app** OAuth client. Enable Gmail API, configure consent, add your controlled account as a test user for external testing and save the downloaded client JSON as `.tools/gmail/client.json`. The script installs its own dependencies through uv. First use opens Google consent for Gmail read-only access and sending mail, even in preview. It requests only message metadata. Keep the downloaded client file and cached `.tools/gmail/token.json` private. To switch accounts, move the cached token out of that folder before signing in again.

## Preview and send

Replace the three values with the primary Gmail address, the bare email address in `EMAIL_FROM` and your exact `INBOUND_DOMAIN`. Record the timestamp **before** starting the campaign.

```powershell
$since = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
$demo = @('--inbox', 'your-test-account@gmail.com', '--sender', 'billing@example.org', '--domain', 'your-id.resend.app', '--since', "$since")
uv run scripts/gmail_responder.py @demo
```

Click **Start chasing**. Run the same preview again when reminders arrive. It should show a promise for INV-101, silence for INV-102, a dispute for INV-103 and a payment claim for INV-104. Preview sends nothing. To send **real email** and check every ten seconds for two minutes, run

```powershell
uv run scripts/gmail_responder.py @demo --send --watch-seconds 120
```

Omit `--watch-seconds` for one scan. The script only considers the initial `Payment reminder: INV-…` subjects received since the timestamp. It checks Gmail account, sender, recipient and invoice-specific Reply-To on the configured domain. Ambiguous matches are skipped. It uses the original subject, thread ID and message references for [Gmail threading](https://developers.google.com/workspace/gmail/api/guides/threads). Check **Activity** and **Needs attention** after webhook processing. Only a reviewer confirms payments.

One send attempt per inbox and invoice token is recorded in `.tools/gmail/replies.sqlite`, including after restarts. Keep that file and use one machine. A failed or interrupted send remains unconfirmed. Check Sent and the dashboard before replying manually. Manual replies and replies from other machines are not detected. Use a fresh demo project and a fresh timestamp for another run.

## Custom replies

Save an invoice-to-text map as `scenario.local.json`. Omitted invoices and null values stay unanswered. For example,

```json
{"INV-101":"Will pay tomorrow.","INV-102":null,"INV-105":"Thanks, received."}
```

```powershell
uv run scripts/gmail_responder.py @demo --scenario scenario.local.json
```

Add `--send` only after checking the preview. For offline tests without sign-in, run `uv run --no-project scripts/test_gmail_responder.py`.
