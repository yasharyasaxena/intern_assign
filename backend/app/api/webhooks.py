import json
import os
import re
import time

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from app.email.inbound.receiving import _persist_webhook, verify_signature


router = APIRouter()
MAX_WEBHOOK_BYTES = 256 * 1024


@router.post("/api/v1/webhooks/resend", status_code=202)
async def receive(request: Request) -> dict[str, bool]:
    secret = os.getenv("RESEND_WEBHOOK_SECRET")
    if not secret:
        raise HTTPException(503, "Resend webhook is not configured")
    chunks = bytearray()
    async for chunk in request.stream():
        if len(chunks) + len(chunk) > MAX_WEBHOOK_BYTES:
            raise HTTPException(413, "Webhook body too large")
        chunks.extend(chunk)
    body = bytes(chunks)
    event_id = request.headers.get("svix-id", "")
    if not verify_signature(
        body,
        event_id,
        request.headers.get("svix-timestamp", ""),
        request.headers.get("svix-signature", ""),
        secret,
        time.time(),
    ):
        raise HTTPException(401, "Invalid webhook signature")
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(400, "Invalid webhook JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Invalid webhook body")
    if payload.get("type") == "email.received":
        data = payload.get("data")
        email_id = data.get("email_id") if isinstance(data, dict) else None
        if not isinstance(email_id, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,255}", email_id
        ):
            raise HTTPException(400, "Missing receiving email identifier")
        await run_in_threadpool(_persist_webhook, event_id, data)
    return {"accepted": True}
