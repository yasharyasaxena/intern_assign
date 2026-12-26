# Follow-Up Agent

Automate overdue invoice reminders, track payment promises, and route disputes and payment claims to a human reviewer.

[![Watch the demo on Google Drive](docs/watch-demo.svg)](https://drive.google.com/file/d/1fdQ7nDjYmAJwrlFroCtUN2n_3JuF59pN/view?usp=sharing)

[Run with real email](#run-with-real-email) · [Local setup](#local-setup) · [Architecture](#architecture) · [Project structure](#project-structure) · [Database](#database-relationships) · [Tests](#testing-and-evaluation) · [Run guide](RUN_GUIDE.md)

A customer replies to the reminder for INV-101 with “I paid this one. I’ll clear INV-102 tomorrow.” The agent opens a payment review for INV-101 and records a dated promise for INV-102. **Only a reviewer can confirm money received.**

| Workspace | What you can do |
| --- | --- |
| **Needs attention** | Verify claims, allocate partial payments, resolve disputes and resume or close stalled invoices |
| **All invoices** | Search balances, inspect email threads, check the next reminder and export a filtered CSV |
| **Activity** | Trace automated decisions and reviewer actions |
| **Automation** | Start or pause chasing, check both workers and manage failed jobs |

## Run with real email

**Install once → configure `.env` → import your CSV → manage follow-ups in the dashboard.** Customers reply from their usual email client. The agent reads those replies automatically and updates the workspace.

Run the commands below in PowerShell from the repository root, where `compose.yaml` lives.

### 1. Install the prerequisites

| Tool | What it runs | Verify installation |
| --- | --- | --- |
| Docker Desktop with Compose | Dashboard, API, workers and PostgreSQL | `docker compose version` |
| Node.js 22 or later | The local webhook proxy | `node --version` |
| [cloudflared](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/) | A public HTTPS address for Resend | `cloudflared --version` |

Start Docker Desktop. Docker builds the frontend and backend and installs their dependencies. If you already have a public HTTPS endpoint for the webhook, you can skip the local proxy and tunnel.

### 2. Set up your environment

Create `.env` once. If you already have one, edit it in place.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Get a [Gemini API key](https://aistudio.google.com/apikey). In Resend, [verify a sending domain](https://resend.com/domains), [enable receiving](https://resend.com/docs/dashboard/receiving/introduction), and [create API keys](https://resend.com/docs/dashboard/api-keys/permissions). Gemini receives the reply text and matched invoice context. API charges may apply.

Update these entries in `.env`. Keep the database and port settings from [`.env.example`](.env.example) for the commands below.

```dotenv
EMAIL_MODE=resend
EMAIL_FROM=accounts@your-company.com
INBOUND_DOMAIN=your-receiving-domain.resend.app
RESEND_API_KEY=your_sending_key
RESEND_RECEIVING_API_KEY=your_full_access_receiving_key
RESEND_WEBHOOK_SECRET=

LLM_PROVIDER=gemini
GEMINI_MODEL=gemini-3.5-flash-lite
GEMINI_API_KEY=your_gemini_key

PLAYBOOK_DAY_SECONDS=86400
FINAL_GRACE_DAYS=1
```

Use the bare receiving domain for `INBOUND_DOMAIN`. You'll fill in the webhook secret below. Keep `.env` private. Shell environment variables override values in this file.

**Live reminders go directly to each customer's `contact_email` from the CSV.** If you previously used the demo, remove any `TEST_INBOX_MAP` override from the live environment and keep the demo in a separate Compose project.

**For live campaigns, use `PLAYBOOK_DAY_SECONDS=86400`.** Reminders are due on days 0, 3 and 7. The template's 60-second setting compresses all three reminders into about seven minutes.

#### Connect incoming replies

Resend needs a public address to notify the agent. In a second terminal, start the proxy. It forwards only `POST /api/v1/webhooks/resend` to the backend on port 8000.

```powershell
node .\scripts\resend-webhook-proxy.cjs 8000
```

In a third terminal, start the tunnel to the proxy.

```powershell
cloudflared tunnel --url http://127.0.0.1:8123
```

1. Copy the HTTPS URL printed by `cloudflared`.
2. In [Resend Webhooks](https://resend.com/webhooks), create an endpoint at `https://<your-tunnel-host>/api/v1/webhooks/resend` and select **email.received**.
3. Paste the endpoint's signing secret into `RESEND_WEBHOOK_SECRET` in `.env`.

Keep both terminals running while receiving replies. If you restart the temporary tunnel, update the endpoint in Resend with its new URL. Keep the dashboard and other API routes local.

### 3. Prepare your invoices CSV

Use a UTF-8 CSV with one row per overdue invoice and exactly these seven headers. You can also use the [supplied CSV](followup-agent-assignment/followup-agent-assignment/invoices.csv) as a template.

```csv
customer,contact_name,contact_email,invoice_no,invoice_date,due_date,amount_inr
Atlas Traders,Anita Rao,anita@example.com,INV-101,2026-01-05,2026-02-05,75090.00
Atlas Traders,Anita Rao,anita@example.com,INV-102,2026-01-10,2026-02-10,42100.00
North Star,Ravi Das,ravi@example.com,INV-103,2026-01-12,2026-02-12,18500.50
```

- Use a unique `invoice_no` for each invoice and consistent contact details for each customer.
- Use `YYYY-MM-DD` dates. The due date must be on or after the invoice date. Enter positive INR amounts with up to two decimal places, without currency symbols or thousands separators.
- Include only invoices you intend to chase. The importer accepts future due dates, and **Start chasing** picks up every Ready invoice.

In your first terminal, set the path to your file. Keep the CSV outside the repository if it contains customer data.

```powershell
$csv = (Resolve-Path -LiteralPath 'C:\Invoices\overdue.csv' -ErrorAction Stop).Path
```

Check each `contact_email` before importing. Replace the example addresses with real customer addresses. The app blocks delivery to placeholder domains such as `example.com`.

### 4. Start the agent and import your CSV

Run these commands in the terminal where you set `$csv`. The first starts the services and applies database migrations. The second mounts your file read-only for the import.

```powershell
docker compose -p followup-live up --build --detach --wait
docker compose -p followup-live run --rm --no-deps --volume "${csv}:/tmp/invoices.csv:ro" backend python -m app.cli.import_invoices /tmp/invoices.csv
```

The importer prints the invoice count, customer count and total amount. Compare them with your CSV. New invoices appear as **Ready** and wait for you to start the campaign.

### 5. Manage everything from the dashboard

Open [http://localhost:3000](http://localhost:3000). From here, the workers handle delivery, incoming replies and scheduled follow-ups automatically.

1. **All invoices** — Check the imported invoice numbers, balances and Ready statuses.
2. **Automation** — Confirm both workers are online and the dashboard shows live delivery to CSV addresses. Check **Ready to start**, select **Start chasing**, and confirm the number of initial reminders. This includes Ready invoices from earlier imports.
3. **Activity** — Check the first email submissions. Customers use **Reply** from the same address listed in `contact_email`. The invoice-specific reply address connects the response to its thread.
4. **All invoices → Invoice conversation** — Open an invoice to read the exchange and see its status and next action. The visible workspace refreshes about every five seconds.
5. **Needs attention** — Review exceptions and record your decisions. Only confirmed payments reduce the outstanding balance.

| What happens | What you see | What to do |
| --- | --- | --- |
| “I'll pay tomorrow.” | **Promised** with a date | Reminders pause. A missed deadline appears in **Needs attention**. |
| “I paid by bank transfer.” | **Payment review** | Verify the transfer, confirm or allocate the amount, or mark it as unreceived. |
| “The quantity on this invoice is wrong.” | **Disputed** | Review the reason, resolve and resume, or close with a note. |
| “Thanks, received.” | Reply in the conversation | Reminders continue. The invoice can reach **No actionable reply** after final grace. |
| No response | **No reply** after final grace | Resume chasing or close the invoice. |
| A verified reply fails after retries | **Automation → Failed jobs** | Affected reminders stay on hold. Retry processing or dismiss the failure after review. |

Use **Automation → Pause automation** to pause outgoing reminders and **Resume automation** to continue. Keep Docker and the webhook connection running so customers can reply while the dashboard is closed.

### 6. Import another batch or stop the agent

For another CSV, repeat steps 3 and 4 with the new path, then start the Ready invoices from **Automation**. Reusing `followup-live` preserves the database. Reimporting identical rows preserves progress. Conflicting rows roll back the whole batch.

To stop the services, run the following command and stop the proxy and tunnel with Ctrl+C. The database volume is retained.

```powershell
docker compose -p followup-live down
```

## Local setup

### Optional test inboxes

To test real email without contacting customers, use a separate Compose project and add a nonempty map to its environment file. Replace both placeholders with addresses you control.

```dotenv
TEST_INBOX_MAP='{"Atlas Traders":"<first-inbox>","North Star":"<second-inbox>"}'
```

With `EMAIL_MODE=resend`, this sends real messages to the mapped inboxes only. Reply from those inboxes. Every customer in the test database needs a mapping. A missing entry blocks campaign start. See the [controlled test walkthrough](RUN_GUIDE.md#3-configure-live-email-and-multiple-inboxes).

An unset, blank or `{}` map selects CSV delivery. Keep the same setting throughout a campaign. Changing between test and CSV delivery holds scheduled reminders until the original mode is restored.

### Run without sending email

Stop the live stack first if it uses the same ports. To explore the workspace without sending email, keep `EMAIL_MODE=disabled`. The following commands use the standard Compose project on ports 3000 and 8000.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose --env-file .env.example up --build --detach --wait
docker compose --env-file .env.example exec backend python -m app.cli.import_invoices /data/invoices.csv
```

A fresh import shows **43 Ready invoices across 20 customers**. Open the [workspace](http://localhost:3000), [API readiness check](http://localhost:8000/health) or [API docs](http://localhost:8000/docs). Stop this stack with `docker compose --env-file .env.example down`.

<details>
<summary>Run the isolated dashboard simulation</summary>

Configure `GEMINI_API_KEY` in `.env` first. The script requires Compose 2.24.4 or newer. It uses a separate database, simulates email delivery and calls the configured classifier for four sample replies.

```powershell
.\scripts\simulate.ps1
```

Open the [demo workspace](http://localhost:3100). The five invoices demonstrate a promise, silence, a dispute, a payment claim and an acknowledgement. Run `.\scripts\simulate.ps1 -Stop` to finish. See the [demo guide](RUN_GUIDE.md#automated-dashboard-demo) for custom replies.

</details>

## Architecture

```mermaid
flowchart LR
    UI["Next.js workspace"] <-->|HTTP| API["FastAPI"]
    API <-->|Read and update| DB[("PostgreSQL")]
    CSV["CSV importer"] --> DB
    DB <--> S["Scheduler"]
    S -->|Reminders| Mail["Resend"]
    Mail <-->|Email| C["Customer"]
    Mail -->|Signed webhook| API
    DB <--> W["Reply worker"]
    W -->|Retrieve email| Mail
    W <-->|Structured extraction| AI["Gemini or Ollama"]
```

PostgreSQL holds both the business records and the work queues. The scheduler can process other invoices while the reply worker waits for a model response. The reply worker claims work in a short transaction and renews its lease during processing. An expired lease lets another worker recover the job.

### How a reply changes an invoice

1. **Receive.** The webhook verifies the signature, stores the event once and returns HTTP 202. That response acknowledges receipt. The reply worker processes the message asynchronously.
2. **Match.** The worker removes quoted history and checks the sender against the customer's email or test inbox, then checks the reply address, thread headers and invoice references. Conflicting customer matches are logged and left unapplied.
3. **Extract.** One model request per eligible reply can return several statements. Each includes an intent, proposed invoice targets and supporting text. Empty messages and replies marked automatic in the headers bypass the model.
4. **Verify.** Python checks the quotes, invoice ownership, eligibility, counts, exclusions, dates and amounts. It can apply a clear statement while logging an ambiguous one from the same email. A vague commitment such as “we'll pay soon” supplies no deadline for pausing reminders.
5. **Apply.** The worker saves validated analysis, rechecks the invoice context, and applies changes in a transaction. If application fails, a retry can reuse the saved analysis when the input still matches.

### When something fails

| Situation | Behavior and recovery |
| --- | --- |
| Duplicate webhook or outbound retry | Unique event identifiers prevent duplicate processing. Delivery retries reuse the original idempotency key. |
| Invalid model output | The worker allows one additional extraction attempt. Persistent failures appear under **Automation → Failed jobs**. |
| Temporary provider failure | The worker retries with increasing delays and respects provider retry guidance. Check the worker logs if failures persist. |
| Verified reply awaiting processing or review | Affected reminders, final escalation and promise expiry wait. A failed verified reply also holds later replies for that customer in order. |
| Reviewer intervention | **Retry job** requeues the stored reply. **Dismiss reply** releases its hold without applying the proposed actions. Both decisions appear in Activity. |

## Invoice workflow

Importing an invoice puts it in **Ready**. When an operator selects **Start chasing**, the app checks the recipient addresses and remaining daily capacity. Each ready invoice gets a separate cycle with its recipient source and a snapshot of the [playbook](followup-agent-assignment/followup-agent-assignment/playbook.json).

```mermaid
flowchart TD
    A[Import invoices] --> B[Ready]
    B -->|Start chasing| C[Chasing]
    C --> D["Send reminder on day 0, 3 or 7"]
    D --> E{What happens next?}
    E -->|No reply or acknowledgement| F{More steps?}
    F -->|Yes| G[Wait for next step]
    G --> C
    F -->|No| H[Wait through final grace period]
    H --> I[No reply or no actionable reply]
    E -->|Dated commitment| J[Promised]
    J -->|Deadline missed| K[Promise overdue]
    J -->|Customer reports payment| L[Payment review]
    E -->|Payment claim| L
    E -->|Dispute| M[Disputed]
    I --> R[Human review]
    K --> R
    L --> R
    M --> R
    R -->|Full payment confirmed| P[Paid]
    R -->|Close with a note| Q[Closed]
    R -->|Resolve, reject or allocate part| S[Recalculate balance and open obligations]
    S -->|Eligible to resume| C
    S -->|Active promise| J
    S -->|Another review open| R
```

**Two clocks govern the workflow.** Reminder days count from the cycle start. With the demo defaults, reminders are due at 0, 3 and 7 minutes, and the final grace period ends around minute 8. Payment promises use calendar dates in **Asia/Kolkata**. A promise for tomorrow stays valid through tomorrow even during an accelerated demo.

A reviewer can resume chasing at the next unsent step after its usual gap. An exhausted sequence starts a new cycle. A partial payment reduces the outstanding balance, and any remaining review or active promise takes priority over restarting reminders.

## Project structure

```text
.
├── backend/
│   ├── app/
│   │   ├── main.py           FastAPI entry point
│   │   ├── api/              Workspace, automation, reviews and webhooks
│   │   ├── ai/               Classifier, schemas, verification and providers
│   │   ├── cli/              Import, simulation and evaluation commands
│   │   ├── core/             Configuration and database connections
│   │   ├── email/
│   │   │   ├── inbound/      Receiving, matching and processing
│   │   │   └── outbound/     Campaigns, playbook, jobs and delivery
│   │   ├── models/           SQLAlchemy tables
│   │   ├── services/         Invoice lifecycle and reviewer decisions
│   │   └── workers/          Scheduler, reply worker and heartbeats
│   ├── migrations/           Alembic schema revisions
│   └── tests/                Unit and PostgreSQL integration tests
├── frontend/
│   ├── app/                  Next.js dashboard and API proxy
│   └── tests/                Chromium end-to-end tests
├── followup-agent-assignment/  Original brief and fixtures
├── scripts/                  Webhook proxy and demo tools
├── compose.yaml              Application services
├── compose.simulation.yaml   Isolated demo overrides
└── RUN_GUIDE.md              Detailed walkthroughs
```

To trace a payment claim, start at [inbound processing](backend/app/email/inbound/processing.py), follow [reply application](backend/app/services/replies.py), then inspect [payment verification](backend/app/services/payments.py).

## Database relationships

The diagram follows the invoice, message and payment records. Read `||` as exactly one, `o|` as zero or one, and `o{` as zero or more.

```mermaid
erDiagram
    customers ||--o{ invoices : owns
    customers o|--o{ inbound_events : verified_for
    customers o|--o{ email_messages : exchanges
    invoices ||--o{ followup_cycles : has
    followup_cycles ||--o{ outbound_jobs : schedules
    outbound_jobs o|--o| email_messages : sends
    inbound_events o|--o| email_messages : produces
    email_messages ||--o| reply_analyses : has
    email_messages ||--o{ message_invoices : links
    invoices ||--o{ message_invoices : links
    invoices ||--o{ payment_promises : tracks
    email_messages o|--o{ payment_promises : originates
    email_messages o|--o{ payment_claims : originates
    payment_claims ||--o{ payment_allocations : splits_into
    invoices ||--o{ payment_allocations : receives
    invoices ||--o{ disputes : has
    email_messages o|--o{ disputes : raises
    invoices o|--o{ review_tasks : requires
    email_messages o|--o{ review_tasks : triggers
    invoices o|--o{ activity_logs : appears_in
    email_messages o|--o{ activity_logs : appears_in
```

Two relationships explain how the system handles a single email about several invoices.

- **`message_invoices`** records which invoices a conversation concerns. One reply can appear in several invoice histories.
- **`payment_allocations`** records how a reviewer distributes a confirmed payment. For example, a ₹80,000 claim can cover ₹50,000 on one invoice and ₹30,000 on another. If the second invoice had ₹40,000 outstanding, ₹10,000 remains.

A claim records what the customer reported. A promise records a future commitment. A review task tracks the decision a person still needs to make. The two independent operational tables are `automation_settings` for the global pause switch and `worker_health` for each worker's heartbeat and last successful run.

## Configuration

Gemini is the default in Compose, the environment template and the Python backend. To use Ollama locally, set `LLM_PROVIDER=ollama`, start Ollama and run `ollama pull qwen3.5:4b`. Set `OLLAMA_MODEL` to change the model. Docker Desktop reaches the host at `http://host.docker.internal:11434`.

<details>
<summary>Timing, capacity and model settings</summary>

| Setting | Compose default | Purpose |
| --- | --- | --- |
| `PLAYBOOK_DAY_SECONDS` | `60` | Use `86400` for real-day reminder timing |
| `FINAL_GRACE_DAYS` | `1` | Playbook days after the last reminder |
| `SCHEDULER_INTERVAL_SECONDS` | `5` | Worker polling interval |
| `EMAIL_DAILY_LIMIT` | `100` | Daily submission capacity |
| `EMAIL_REQUESTS_PER_SECOND` | `2` | Outbound rate limit |
| `LLM_PROVIDER` | `gemini` | Uses `gemini-3.5-flash-lite` unless overridden by `GEMINI_MODEL` |
| `LLM_GEMINI_TIMEOUT_SECONDS` / `LLM_OLLAMA_TIMEOUT_SECONDS` | `45` / `120` | Request timeouts |
| `LLM_OLLAMA_CONTEXT_SIZE` | `8192` | Local model context window in tokens |
| `LLM_MAX_INPUT_BYTES` | `24000` | Serialized reply and invoice context limit |

See [the environment template](.env.example) for ports, database credentials and model names. When using bundled PostgreSQL, keep `postgres` as the database host and match the credentials in `DATABASE_URL`.

</details>

## Testing and evaluation

Run the backend suite from the repository root against the email-disabled quick-start stack. PostgreSQL tests use temporary schemas.

```powershell
docker compose --env-file .env.example config --quiet
docker compose --env-file .env.example exec backend sh -c 'TEST_DATABASE_URL=$DATABASE_URL python -m unittest discover -s tests -v'
```

For browser tests, use Node.js 22 or later and a fresh workspace with the 43 invoices imported. Set `E2E_BASE_URL` if the workspace uses a different port.

```powershell
Set-Location .\frontend
if (Test-Path package-lock.json) { npm ci } else { npm install }
npx playwright-core install chromium
npm run build
npm run test:e2e
Set-Location ..
```

### Classifier benchmark

The benchmark uses the [41 supplied replies](followup-agent-assignment/followup-agent-assignment/sample_replies.md) and ten additional cases covering relative dates, invoice groups, exclusions and ambiguity. It uses fixture data and a fixed receipt time. It calls the selected model without sending email or changing workspace invoices.

| Recorded run | Exact invoice and intent matches | Validation failures | Median latency | p95 latency |
| --- | ---: | ---: | ---: | ---: |
| Gemini `gemini-3.5-flash-lite` | 50/51 | 1 | 1.35 s | 1.95 s |

Gemini passed all 19 date checks and both instalment cases. Its one rejected response named the correct invoices but supplied contradictory reference labels. These measurements cover one fixture run. Model output and latency can vary.

To inspect the 41 fixture cases offline, run `docker compose exec backend python -m app.cli.evaluate_replies --samples /data/sample_replies.md --invoices /data/invoices.csv`. To run the live benchmark from the repository root, set `GEMINI_API_KEY` in `.env` first. Each run can use 51 requests plus up to eight retries.

```powershell
$reports = (New-Item -ItemType Directory -Force .\evaluation-results).FullName
$run = Get-Date -Format yyyyMMdd-HHmmss
docker compose run --rm --no-deps --env EMAIL_MODE=disabled --volume "${reports}:/reports" backend python -m app.cli.benchmark_replies --output "/reports/$run.json" --budget "/reports/$run-ledger.json"
```

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| **Start chasing** is disabled | Check delivery mode, CSV email addresses, provider credentials and remaining capacity. For test delivery, check that every customer has a mapping. |
| A reply arrived but nothing changed | Check **Activity** for unmatched or ambiguous replies and **Automation** for pending jobs. HTTP 202 covers webhook intake only. |
| A worker is offline or a reminder is held | For the live project, run `docker compose -p followup-live logs --tail 100 worker reply-worker` and check failed jobs before retrying. |
| Reimporting the CSV keeps previous progress | Identical imports preserve state. Use a new Compose project for a fresh demo. Conflicting rows roll back the batch. |

See the [assignment brief](followup-agent-assignment/followup-agent-assignment/README.md) for the original requirements and the [run guide](RUN_GUIDE.md) for migration, simulation and live testing procedures.
