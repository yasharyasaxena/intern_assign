import base64
import binascii
import hmac
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request as ProviderRequest, urlopen

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.database import get_engine
from app.models import InboundEvent


def verify_signature(
    body: bytes,
    event_id: str,
    timestamp: str,
    signatures: str,
    secret: str,
    now: float,
) -> bool:
    """Verify the raw payload against Resend's Svix headers."""
    if not event_id or len(event_id) > 255 or not secret.startswith("whsec_"):
        return False
    try:
        seconds = int(timestamp)
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
    except (ValueError, binascii.Error):
        return False
    if not key or abs(now - seconds) > 300:
        return False
    content = f"{event_id}.{timestamp}.".encode() + body
    expected = base64.b64encode(hmac.digest(key, content, "sha256"))
    return any(
        hmac.compare_digest(expected, item[3:].encode())
        for item in signatures.split()
        if item.startswith("v1,")
    )


def _persist_webhook(event_id: str, data: dict) -> None:
    with Session(get_engine()) as session, session.begin():
        session.execute(
            insert(InboundEvent)
            .values(provider="resend", provider_event_id=event_id, payload=data)
            .on_conflict_do_nothing(index_elements=["provider", "provider_event_id"])
        )


class ReceivingError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


def _retrieve(email_id: str) -> dict:
    key = os.getenv("RESEND_RECEIVING_API_KEY") or os.getenv("RESEND_API_KEY")
    if not key:
        raise ReceivingError("Resend receiving API key is not configured", retryable=False)
    request = ProviderRequest(
        f"https://api.resend.com/emails/receiving/{quote(email_id, safe='')}",
        headers={"Authorization": f"Bearer {key}", "User-Agent": "followup-agent/1.0"},
    )
    try:
        with urlopen(request, timeout=12) as response:
            data = json.loads(response.read(8 * 1024 * 1024))
    except HTTPError as exc:
        raise ReceivingError(
            f"Resend receiving request failed with HTTP {exc.code}",
            retryable=exc.code in {408, 429} or 500 <= exc.code < 600,
        ) from exc
    except (URLError, TimeoutError, ValueError) as exc:
        raise ReceivingError(
            "Resend receiving request did not return valid email data"
        ) from exc
    if not isinstance(data, dict):
        raise ReceivingError("Resend returned invalid email data")
    return data
