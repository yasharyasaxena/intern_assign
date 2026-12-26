# Follow-Up Agent Run Guide

Run the commands from the repository root in PowerShell. Use Docker Desktop for the app and PostgreSQL. For a live email test, also have Node.js, `cloudflared` or an existing HTTPS tunnel, and inboxes you control.

## Automated dashboard demo

With Docker Desktop running and a classifier configured in `.env`, run this from the repository root.

```powershell
.\scripts\simulate.ps1
```

Open [the simulation workspace](http://localhost:3100). The script imports all 43 invoices, starts INV-101 through INV-105 and queues four replies. No need to click **Start chasing**. Live delivery is disabled, so the live email configuration warning is expected. The scheduler simulates reminder delivery, and the reply worker processes replies in the background. Check **Activity** and **Automation** for progress and retries.

| Invoice | Simulated behavior |
|---|---|
| INV-101 | Promises payment tomorrow |
| INV-102 | Stays silent through follow-ups and final grace |
| INV-103 | Disputes the amount |
| INV-104 | Claims payment, requiring human review |
| INV-105 | Acknowledges receipt while reminders continue |

All four replies use the configured classifier. Gemini sends reply text and invoice context to Google. For local inference use Ollama with the configured model running. Use `-EnvFile .env.smoke` to choose a different configuration. The override clears Resend credentials, disables email, and pins PostgreSQL to a dedicated database and volume. It uses ports 3100 and 8100 and requires Docker Compose 2.24.4 or newer for `!override`.

For additional replies, choose one of these commands. Repeating the same case or identical custom text in a cycle skips duplicate processing.

```powershell
.\scripts\simulate.ps1 -SimulationArgs @('--invoice','INV-106','--reply','Will pay tomorrow.')
.\scripts\simulate.ps1 -SimulationArgs @('--case','3','--case','5')
```

Stop the demo before using the same ports for a fresh project. Stopping preserves its database. Use a new project name beginning with `followup-sim-` for each clean run.

```powershell
.\scripts\simulate.ps1 -Stop
.\scripts\simulate.ps1 -Project followup-sim-samples -SimulationArgs @('--all-cases')
.\scripts\simulate.ps1 -Project followup-sim-samples -Stop
```

The 41 samples share invoice state and use today's receipt time, so earlier replies can affect later results and dates in the fixtures can be past due. For independent scoring see section 5. For real delivery with one Gmail account, follow [the Gmail responder guide](scripts/GMAIL.md) and use a separate live project.

## 1. Stop the old demo containers

```powershell
$oldProjects = 'followup-smoke', 'followup-smoke-verified', 'followup-smoke-fresh'
foreach ($project in $oldProjects) {
    docker compose --env-file .env.smoke -p $project down
}
docker compose ls --all
```

These commands remove the named demo projects' containers and networks. Their PostgreSQL volumes and import history are preserved. If the separately started `intern_assign` project is also an abandoned demo, stop it with `docker compose -p intern_assign down`. Leave any Compose projects you still use running.

## 2. Start with four invoices

Use a fresh project name for a clean database. If `followup-final` already has data you want to keep, choose a new name. Create `.env.smoke` from `.env.example` if it is missing. Keep your existing Ollama or Gemini settings.

```dotenv
FRONTEND_PORT=3000
BACKEND_PORT=8000
EMAIL_MODE=disabled
PLAYBOOK_DAY_SECONDS=60
FINAL_GRACE_DAYS=1
```

```powershell
$project = 'followup-final'
Import-Csv '.\followup-agent-assignment\followup-agent-assignment\invoices.csv' |
    Select-Object -First 4 |
    Export-Csv '.\invoices.local.csv' -NoTypeInformation -Encoding UTF8
docker compose --env-file .env.smoke -p $project up --build --detach --wait
docker compose --env-file .env.smoke -p $project cp .\invoices.local.csv backend:/tmp/invoices.csv
docker compose --env-file .env.smoke -p $project exec backend python -m app.cli.import_invoices /tmp/invoices.csv
```

Open [the workspace](http://localhost:3000). Check that **All invoices** shows four Ready invoices and **Automation** shows an online worker. The import should report **4 invoices across 3 customers, totaling ₹382,520**. To load the full assignment in a separate project, import `/data/invoices.csv`. It contains 43 invoices across 20 customers.

## 3. Configure live email and multiple inboxes

Keep credentials in the ignored `.env.smoke` file. Use a verified Resend sending domain for multiple recipients. Resend's test sender, `onboarding@resend.dev`, delivers to the email address on your Resend account. The receiving domain can be your Resend-provided `<id>.resend.app` subdomain. [Test sender rules](https://resend.com/docs/guides/neon-integration) · [Resend Receiving](https://resend.com/docs/dashboard/receiving/introduction)

Set `EMAIL_FROM`, `RESEND_API_KEY`, `INBOUND_DOMAIN`, and `RESEND_WEBHOOK_SECRET`. If the sending API key has sending-only access, supply a full-access key in `RESEND_RECEIVING_API_KEY` for retrieving replies. [Resend API key permissions](https://resend.com/docs/dashboard/api-keys/permissions)

This demo uses a test override. Without a nonempty map, Resend sends directly to the CSV addresses. Give each customer an inbox you control and replace the placeholders below. Confirm **Automation** shows test delivery before starting.

```dotenv
TEST_INBOX_MAP='{"Sharma Traders":"inbox-one@example.com","Kaveri Steel Works":"inbox-two@example.com","Patel Packaging":"inbox-three@example.com"}'
```

The app rejects placeholder domains. The two Sharma Traders invoices share the mapped inbox and receive different invoice-specific reply addresses. Reply from the mapped inbox to the individual reminder. For a one-inbox demo, use the same controlled address for all three mappings.

For a temporary public URL, run the proxy and tunnel in separate PowerShell windows. If these are already running for this app and point to port `8000`, reuse them.

```powershell
node .\scripts\resend-webhook-proxy.cjs 8000
```

```powershell
cloudflared tunnel --url http://127.0.0.1:8123
```

The proxy exposes only `POST /api/v1/webhooks/resend` and preserves the raw request body and signature headers. In Resend, subscribe to `email.received` at `https://<public-tunnel-host>/api/v1/webhooks/resend`. Update the webhook endpoint whenever the Quick Tunnel URL changes. Copy that webhook's signing secret into `RESEND_WEBHOOK_SECRET`. [Cloudflare Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)

Set `EMAIL_MODE=resend` in `.env.smoke` and rerun `docker compose --env-file .env.smoke -p $project up --detach --wait`. Open **Automation → Start chasing** and confirm the four initial reminders.

## 4. Demonstrate the real email workflow

Use the text from [sample_replies.md](followup-agent-assignment/followup-agent-assignment/sample_replies.md) in the matching invoice thread.

| Invoice | Demo action | Expected workspace result |
| --- | --- | --- |
| `INV-101` | Reply with sample 1. If its date has passed, replace it with an explicit future date. | **Promised** and the promise date appears in **Next action**. Reminders pause. |
| `INV-102` | Leave the reminder unanswered. | Follow-ups at roughly 3 and 7 minutes, then **No reply** after the final grace period. |
| `INV-103` | Reply with sample 3. | **Disputed** in **Needs attention**. Click **Resolve and resume** to continue chasing. |
| `INV-104` | Reply with sample 5. | **Payment review**. The balance changes only after the reviewer confirms payment. |

Show **Activity** and the invoice's **Conversation** after each action. Promise dates follow Asia/Kolkata calendar time. The accelerated playbook only changes reminder and grace-period timing.

For another run, use a new project name and reply to its newest reminder emails. Each run has its own invoice reply addresses. If a reply appears in Resend but you cannot find it in the workspace, check the webhook delivery status. An HTTP 202 means intake succeeded. Then check **Activity** for matching errors or **Automation** for pending replies and classifier failures.

## 5. Simulate the numbered replies without email

### Replay the email workflow

Run from the repository root in PowerShell. Use the rebuilt backend image and the same Compose project as above. Set `LLM_PROVIDER=gemini` and configure `GEMINI_MODEL` and `GEMINI_API_KEY` for Gemini. The simulator uses an in-memory SQLite database and never calls Resend or updates the workspace. It renders 43 initial reminders, creates replies with quoted history, cleans the text and matches the customer and invoice before classification. It bypasses network delivery, webhook signatures and downstream invoice updates.

```powershell
New-Item -ItemType Directory -Force .\evaluation-results | Out-Null
$report = "simulation-$(Get-Date -Format yyyyMMdd-HHmmss).json"
docker compose --env-file .env.smoke -p $project exec -T backend python -m app.cli.simulate_emails --live --output /tmp/$report
docker compose --env-file .env.smoke -p $project cp backend:/tmp/$report .\evaluation-results\$report
```

Omit `--live` for an offline matching check. A live run sends sample text and invoice context to the configured model. The command saves each case atomically. If interrupted, repeat the command with the same report path and `--resume` before removing the container. Retryable HTTP 429/503 responses get two retries. Increase `--interval` if needed. Copy the report again after resuming. Reports contain customer text and predictions. Keep them in the ignored `evaluation-results/` folder.

Use `--case 11 --case 32 --group-subjects` to test subjects naming several invoices. By default the simulator replies to the first listed invoice for these cases. Group subjects supply extra evidence, so compare them separately. Run offline validation again with `--replay /tmp/$report --output /tmp/rescored.json` in place of the live flags. Use identical fixtures, prompt and case selection.

The JSON separates raw model responses from accepted statements. The combined score requires both the expected intent set and target set. The reviewed score also accounts for sample 2 mentioning both Sharma invoices. Missing cases and rejected outputs count as misses. Inspect per-case statements for amounts, dates and assignments.

### Evaluate text directly

To check relative dates, misspellings and vague promises across New Year, run "docker compose exec -e LIVE_PROMISE_TESTS=1 backend python -m unittest discover -s tests -p test_reply_processing.py -k test_live_promise_dates". This sends four synthetic replies to the configured model.

Use the evaluator to test the model on the supplied text. The command loads all fixture invoices directly and does not depend on the four imported into the workspace. It uses a fixed receipt date of **22 Dec 2026** so relative promises can be scored consistently.

The benchmark runs the 41 supplied replies and ten regression cases and records invoice-specific accuracy, usage and latency. Run it with `EMAIL_MODE=disabled` and the configured provider. Use the same request ledger for the baseline and revision, pick a separate output file for each, and use `--resume` to continue an interrupted run.

```powershell
python -m app.cli.benchmark_replies --output evaluation-results/revision.json --budget evaluation-results/request-ledger.json
```

Run the command from an environment with `backend` on `PYTHONPATH`, or use the backend container with writable report paths. The shared ledger limits the comparison to 110 provider requests. Gemini receives the fixture data when selected.

The fixture-only Gemini comparison used 110 requests, including eight retries. Among the 46 cases that got a response in both runs, average total tokens fell 4% while median latency rose from 1.29 to 1.67 seconds and p95 rose from 2.62 to 3.90 seconds. Offline replay through the final verifier matched invoice and intent on 45/46 in each run, with zero wrong invoice-intent pairs. One instalment case regressed, and the baseline and revised runs ended with one and four HTTP 503 failures respectively. Final prompt changes for approximate dates and automatic notices still need a fresh live accuracy run before the performance and accuracy gates can be considered met.

View the expected cases without calling a model:

```powershell
docker compose --env-file .env.smoke -p $project exec -T backend python -m app.cli.evaluate_replies --samples /data/sample_replies.md --invoices /data/invoices.csv
```

Run a small batch against the configured Ollama or Gemini model:

```powershell
docker compose --env-file .env.smoke -p $project exec -T backend python -m app.cli.evaluate_replies --samples /data/sample_replies.md --invoices /data/invoices.csv --live --case 1 --case 3 --case 5
```

To score all 41, omit the `--case` filters. Save the JSON report locally if you want to compare providers:

```powershell
New-Item -ItemType Directory -Force .\evaluation-results | Out-Null
docker compose --env-file .env.smoke -p $project exec -T backend python -m app.cli.evaluate_replies --samples /data/sample_replies.md --invoices /data/invoices.csv --live |
    Set-Content -Encoding UTF8 .\evaluation-results\sample-replies.json
```

The report compares intent and invoice targets, plus selected claim amounts and promise dates. The evaluator supplies all invoices for the sample customer. Single-invoice headings identify the original thread. Multi-invoice headings leave the original unset. Expected targets are scored separately. Start a new report for this version because older reports used preselected targets. Evaluation leaves the database and email untouched. The real-email walkthrough tests inbox matching, webhook delivery, and invoice state changes. The workspace has no text boxes for injecting simulated replies.

If Gemini returns HTTP 429, check the project's [rate limits](https://ai.google.dev/gemini-api/docs/rate-limits). Use `--interval 15` to space requests by at least 15 seconds. A daily quota still needs to reset before you resume. Save the earlier JSON report as `evaluation-results/sample-replies.json`, then resume with the same configured model:

```powershell
docker compose --env-file .env.smoke -p $project cp .\evaluation-results\sample-replies.json backend:/tmp/previous-evaluation.json
docker compose --env-file .env.smoke -p $project exec -T backend python -m app.cli.evaluate_replies --samples /data/sample_replies.md --invoices /data/invoices.csv --live --resume /tmp/previous-evaluation.json --interval 15 |
    Set-Content -Encoding UTF8 .\evaluation-results\sample-replies-resumed.json
```

The resumed report carries over completed cases, including incorrect predictions, and calls the model only for missing cases or request errors. If the original report is unavailable, use repeated `--case` flags for the cases you want to rerun.

## 6. Stop the demo

Stop the proxy and tunnel with `Ctrl+C` in their windows, then run:

```powershell
docker compose --env-file .env.smoke -p $project down
```

The data remains available in the project's volume.

## Upgrading an existing Compose project

Stop the old `worker` service before rebuilding the project. Use the same Compose project and environment file you normally use. The rebuild runs the database migration and starts the scheduler and reply worker.

```powershell
docker compose stop worker
docker compose up --build --detach --wait
```

Check both worker statuses in Automation. A failed verified reply keeps its reminder hold while it waits for review. Use **Retry job** after resolving a provider or configuration issue, or **Dismiss reply** to release the hold. Check Activity for the recorded action.
