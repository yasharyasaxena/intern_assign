# Follow-Up Agent

Follow-Up Agent imports overdue invoices, schedules email reminders, interprets replies, and brings payment claims, disputes, and stalled invoices into a local review workspace. Email delivery is disabled by default. The dashboard reads PostgreSQL through the application API.

See the [assignment brief](followup-agent-assignment/followup-agent-assignment/README.md) for the end-to-end workflow and submission requirements.
The [final run guide](RUN_GUIDE.md) covers demo cleanup, fresh setup, a multi-inbox walkthrough, and sample-reply evaluation.

## Backend map

Start at [main.py](backend/app/main.py) for HTTP routes or [scheduler.py](backend/app/workers/scheduler.py) for background processing. Paths below are relative to `backend/app/`.

| Package | Responsibility |
| --- | --- |
| `core/` | Database connection, delivery settings and scheduler interval |
| `models/` | SQLAlchemy tables and shared metadata for Alembic |
| `api/` | FastAPI endpoints, operator origin checks and the Resend webhook |
| `services/` | Invoice transitions, reply handling, promises, payment review and dashboard queries |
| `email/` | Inbound matching and processing, outbound campaigns, playbook and delivery jobs |
| `ai/` | Prompt, output schema, validation and Gemini/Ollama adapters |
| `workers/` | Reminder scheduler, inbound reply worker, and worker health |
| `cli/` | Invoice import and reply evaluation |

For a payment claim, trace `email/inbound/processing.py` through `services/replies.py`, then follow the reviewer decision from `api/reviews.py` to `services/reviews.py` and `services/payments.py`.

### How replies select invoices

The sender mapping and reply token or email thread establish the customer and original invoice. The classifier sees that customer's active invoices, plus directly referenced historical invoices as read-only context. It returns an intent, reference type, invoice numbers and quoted evidence for each statement. Python checks the evidence and targets before linking conversations or changing invoice state. For example, “Paid this one, will pay one of the others tomorrow” creates a payment review for the original invoice and logs the unclear promise in Activity. Other invoice schedules continue unchanged.

## Run locally

Use Docker Desktop or another running Docker engine with Docker Compose. From the workspace root, start the services and load the supplied invoice data.

```powershell
docker compose up --build --detach --wait
docker compose exec backend python -m app.cli.import_invoices /data/invoices.csv
```

The first import loads 43 invoices across 20 customers. You can rerun the import with the same CSV. Compose applies Alembic migrations before starting the API and workers, and keeps PostgreSQL data in the `postgres-data` volume.

- Workspace at [localhost:3000](http://localhost:3000)
- API readiness at [localhost:8000/health](http://localhost:8000/health)
- OpenAPI docs at [localhost:8000/docs](http://localhost:8000/docs)

Compose uses local defaults. To change them, run `Copy-Item .env.example .env` and edit `.env`. Keep `DATABASE_URL` in sync with the PostgreSQL settings and percent-encode special characters in the URL credentials. Leave the database hostname as `postgres` when using the bundled database.

Stop the services with `docker compose down`.

## Choose a reply classifier

Copy `.env.example` to `.env` if you have not already done so. Choose one provider and restart Compose after changing it. Replies stay on the Ollama instance you configure when using the Ollama option. The Gemini option sends reply text and the matched invoice context to Google's Gemini API.

| Provider | Settings |
| --- | --- |
| Ollama (default) | Set `LLM_PROVIDER=ollama`. Start Ollama on the host and run `ollama pull qwen2.5:7b`. Compose uses `OLLAMA_BASE_URL=http://host.docker.internal:11434` by default on Docker Desktop. For a backend running directly on the same host as Ollama, use `http://127.0.0.1:11434`. [Ollama chat API](https://docs.ollama.com/api/chat) |
| Gemini | Set `LLM_PROVIDER=gemini` and add `GEMINI_API_KEY`. The default `GEMINI_MODEL` is `gemini-3.1-flash-lite`. [Gemini API reference](https://ai.google.dev/api/generate-content) |

Override `OLLAMA_MODEL` or `GEMINI_MODEL` to use another model with structured JSON support. Each eligible reply gets one extraction request. The model interprets the reply and proposes structured invoice references. Python checks the cited evidence against the reply and resolves those references against verified customer invoices.

Set `LLM_GEMINI_TIMEOUT_SECONDS` or `LLM_OLLAMA_TIMEOUT_SECONDS` to change request timeouts (45 and 120 seconds by default). `LLM_MAX_INPUT_BYTES` limits serialized reply context to 24,000 bytes by default. Ollama also reserves room in its `LLM_OLLAMA_CONTEXT_SIZE` window, which defaults to 8,192 tokens. Oversized requests surface in Automation for review.

## Architecture

- `backend/app` contains FastAPI, the CSV importer, the playbook scheduler, the signed email webhook, and the invoice lifecycle. The reply worker claims inbound events in PostgreSQL, runs inference outside the claim transaction, and saves validated analysis before applying invoice changes. The scheduler handles reminders and promise expiration independently.
- `backend/migrations` defines the PostgreSQL schema under Alembic. Compose runs `alembic upgrade head` through the one-shot `migrate` service.
- `frontend` contains the TypeScript and Next.js workspace for review, invoices, and activity.
- The assignment's CSV, playbook, and sample replies remain under `followup-agent-assignment/followup-agent-assignment`. Compose mounts them read-only under `/data` for backend commands.

## Run a live campaign

1. Configure Ollama or Gemini above. Enter a Resend-verified sender in `EMAIL_FROM`, a receiving domain in `INBOUND_DOMAIN`, and the API keys. Use a sending key for `RESEND_API_KEY` and a full-access key for `RESEND_RECEIVING_API_KEY` to retrieve received mail. [Resend receiving setup](https://resend.com/blog/inbound-emails) · [Resend API key permissions](https://resend.com/docs/dashboard/api-keys/permissions)
2. Set `TEST_INBOX_MAP` to a single-quoted JSON object keyed by the exact customer names in the CSV. Map all 20 names to inboxes you control. Use the mapped email address to reply to the reminder.
3. Create a public HTTPS tunnel with an ingress rule limited to the webhook path and a final 404 rule. Add the endpoint to Resend for `email.received` events and store its signing secret in `RESEND_WEBHOOK_SECRET`. [Cloudflare Tunnel configuration](https://developers.cloudflare.com/tunnel/features/locally-managed-tunnels/configuration-file/)

   ```yaml
   ingress:
     - hostname: hooks.your-domain.example
       path: ^/api/v1/webhooks/resend$
       service: http://127.0.0.1:8000
     - service: http_status:404
   ```

4. Set `EMAIL_MODE=resend`, then run `docker compose up --build --detach --wait` again. Open **Automation** and start the campaign. Importing the CSV alone does not start collection.

The supplied playbook sends on days 0, 3, and 7. The default local timing uses 60 seconds per playbook day with one additional day after the final notice. Set `PLAYBOOK_DAY_SECONDS=86400` for real-day timing. Promise deadlines follow calendar dates in Asia/Kolkata. The 43 invoices can generate up to 129 messages per cycle, so set `EMAIL_DAILY_LIMIT` to match the provider quota. The worker spreads sends across its configured rate limit and records provider errors in Activity.

Use **Needs attention** to confirm or reject payment claims, resolve disputes, resume chasing, or close an invoice with a note. Payment confirmation requires allocation when a claim covers multiple invoices. A reply can pause reminders, but only a reviewer can confirm money received.

- **All invoices** shows balances, playbook progress, and the email conversation. Export CSV keeps the current search and filters.
- **Activity** records what happened and why. Filter it to find a particular invoice or event.
- **Automation** shows scheduler and reply worker health, pending reply age and jobs that need operator attention. A verified failed reply holds reminders for the affected invoices. Retry the reply to resume processing, or dismiss it to release the hold. Both actions appear in Activity. An outbound retry uses the original idempotency key while the step and key are still eligible.

### Walk through a live campaign

1. After starting, confirm that the first reminders arrive in your mapped inboxes and that the workspace shows the corresponding email submissions.
2. Reply from a mapped inbox with a dated promise, a dispute, or a claimed payment. Use different invoices to see how each reply changes the queue and pauses that invoice's follow-ups.
3. Resolve a dispute or reject a claim, then check the next scheduled reminder. Confirm a payment allocation and check the new balance and audit entry.
4. Leave an invoice unanswered through the final grace period to see **No reply**. Send a simple acknowledgement on another invoice to see **No actionable reply** after its sequence finishes.

To automate replies, run `./scripts/simulate.ps1` from PowerShell for an [isolated dashboard demo](RUN_GUIDE.md#automated-dashboard-demo) or use the [one-account Gmail responder](scripts/GMAIL.md) for real delivery. The evaluation CLI remains available for classifier-only checks.

## Validate

Run these from the workspace root.

```powershell
docker compose config --quiet
docker compose exec backend sh -c 'TEST_DATABASE_URL=$DATABASE_URL python -m unittest discover -s tests -v'
```

The PostgreSQL tests create and drop their own temporary schemas.

Run the browser suite against a fresh local stack with the CSV imported and `EMAIL_MODE=disabled`. From `frontend`, install dependencies and Chromium, then run the suite.

```powershell
npm install
npx playwright-core install chromium
npm run test:e2e
```

Set `E2E_BASE_URL` to test a workspace on another port. The default is `http://127.0.0.1:3000`.

The default browser suite reads workspace data and downloads a CSV. To also test a review decision, use an isolated stack with email disabled and exactly one open dispute. Set `E2E_DISPUTE_INVOICE` to that invoice number. That test resolves the dispute and resumes the invoice in the test database.

Use the supplied sample replies to inspect the 41 labelled evaluation cases locally.

```powershell
docker compose exec backend python -m app.cli.evaluate_replies --samples /data/sample_replies.md --invoices /data/invoices.csv
```

Use `--predictions <file.json>` to score saved classifier output keyed by sample number. Add `--live` to run the 41 samples through your selected Ollama or Gemini model. The evaluation runs without touching the application database or sending email.

To check the workspace independently with Node.js 22 and npm, run the following. Both local setup and the Docker build use `npm ci` when a lockfile is available and `npm install` otherwise.

```powershell
Set-Location .\frontend
if (Test-Path .\package-lock.json) { npm ci } else { npm install }
npm run build
npm run dev
```
