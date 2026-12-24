from fastapi import FastAPI

from app.api import automation, health, invoices, reviews, webhooks, workspace

app = FastAPI(title="Follow-Up Agent API")
for module in (webhooks, workspace, invoices, reviews, automation, health):
    app.include_router(module.router)
