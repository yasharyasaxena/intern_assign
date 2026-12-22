# Follow-Up Agent

Phases 1 and 2 provide the PostgreSQL schema, invoice importer, FastAPI health endpoint, and idle worker. The Next.js workspace shows empty states until API integration is added. Sending reminders, processing replies, and recording review actions are deferred to later phases.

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

- `backend/app` contains the FastAPI entry point, SQLAlchemy models, CSV import command, and worker entry point. The worker verifies its database connection at startup and then waits for shutdown.
- `backend/migrations` defines the PostgreSQL schema under Alembic. Compose runs `alembic upgrade head` through the one-shot `migrate` service.
- `frontend` contains the TypeScript and Next.js workspace for review, invoices, and activity.
- The assignment's CSV, playbook, and sample replies remain under `followup-agent-assignment/followup-agent-assignment`. Compose mounts them read-only under `/data` for backend commands.

## Validate

Run these from the workspace root.

```powershell
docker compose config --quiet
docker compose exec backend sh -c 'TEST_DATABASE_URL=$DATABASE_URL python -m unittest discover -s tests -v'
```

The PostgreSQL tests create and drop their own temporary schemas.

To check the workspace independently with Node.js 22 and npm, run the following. Both local setup and the Docker build use `npm ci` when a lockfile is available and `npm install` otherwise.

```powershell
Set-Location .\frontend
if (Test-Path .\package-lock.json) { npm ci } else { npm install }
npm run build
npm run dev
```
