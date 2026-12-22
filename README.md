# Follow-Up Agent

Follow-Up Agent imports overdue invoices, schedules email reminders, interprets replies, and brings payment claims, disputes, and stalled invoices into a local review workspace. Email delivery is disabled by default. The dashboard reads PostgreSQL through the application API.

See the [assignment brief](followup-agent-assignment/followup-agent-assignment/README.md) for the end-to-end workflow and submission requirements.

## Run locally

Use Docker Desktop or another running Docker engine with Docker Compose. From the workspace root, start the services and load the supplied invoice data.

```powershell
docker compose up --build --detach --wait
docker compose exec backend python -m app.import_invoices /data/invoices.csv
```

The first import loads 43 invoices across 20 customers. You can rerun the import with the same CSV. Compose applies Alembic migrations before starting the API and worker, and keeps PostgreSQL data in the `postgres-data` volume.

- Workspace at [localhost:3000](http://localhost:3000)
- API readiness at [localhost:8000/health](http://localhost:8000/health)
- OpenAPI docs at [localhost:8000/docs](http://localhost:8000/docs)

Compose uses local defaults. To change them, run `Copy-Item .env.example .env` and edit `.env`. Keep `DATABASE_URL` in sync with the PostgreSQL settings and percent-encode special characters in the URL credentials. Leave the database hostname as `postgres` when using the bundled database.

Stop the services with `docker compose down`.

## Architecture

- `backend/app` contains FastAPI, the CSV importer, the playbook scheduler, the signed email webhook, and the invoice lifecycle. The worker handles incoming replies and expired promises before processing queued sends.
- `backend/migrations` defines the PostgreSQL schema under Alembic. Compose runs `alembic upgrade head` through the one-shot `migrate` service.
- `frontend` contains the TypeScript and Next.js workspace for review, invoices, and activity.
- The assignment's CSV, playbook, and sample replies remain under `followup-agent-assignment/followup-agent-assignment`. Compose mounts them read-only under `/data` for backend commands.

## Run a live campaign

1. Copy `.env.example` to `.env`. Enter a Resend-verified sender in `EMAIL_FROM`, a receiving domain in `INBOUND_DOMAIN`, and the API keys. Use a sending key for `RESEND_API_KEY` and a full-access key for `RESEND_RECEIVING_API_KEY` to retrieve received mail. Set `OPENAI_API_KEY` for classification. [Resend receiving setup](https://resend.com/blog/inbound-emails) · [Resend API key permissions](https://resend.com/docs/dashboard/api-keys/permissions)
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

Use **Needs attention** to confirm or reject payment claims, resolve disputes, resume chasing, or close an invoice with a note. Payment confirmation requires allocation when a claim covers multiple invoices. A reply can pause reminders, but only a reviewer can confirm money received. **All invoices** shows balances and progress, and **Activity** records changes and their reasons.

## Validate

Run these from the workspace root.

```powershell
docker compose config --quiet
docker compose exec backend sh -c 'TEST_DATABASE_URL=$DATABASE_URL python -m unittest discover -s tests -v'
```

The PostgreSQL tests create and drop their own temporary schemas.

Use the supplied sample replies to inspect the 41 labelled evaluation cases locally.

```powershell
docker compose exec backend python -m app.evaluate_replies --samples /data/sample_replies.md --invoices /data/invoices.csv
```

Use `--predictions <file.json>` to score saved classifier output keyed by sample number. Add `--live` to send the sample text and invoice context to OpenAI with your configured API key. The evaluation runs without touching the application database or sending email.

To check the workspace independently with Node.js 22 and npm, run the following. Both local setup and the Docker build use `npm ci` when a lockfile is available and `npm install` otherwise.

```powershell
Set-Location .\frontend
if (Test-Path .\package-lock.json) { npm ci } else { npm install }
npm run build
npm run dev
```
