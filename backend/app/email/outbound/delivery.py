import json
import re
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from app.core.config import DeliveryConfig


@dataclass(frozen=True)
class Dispatch:
    job_id: int
    invoice_id: int
    attempt: int
    idempotency_key: str
    payload: dict


class DeliveryError(Exception):
    def __init__(self, message: str, retryable: bool, retry_after: int = 0):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _provider_error_detail(error: HTTPError, api_key: str) -> str:
    try:
        body = error.read(4096).decode("utf-8", errors="replace")
    except (AttributeError, OSError):
        return ""
    try:
        response = json.loads(body)
    except ValueError:
        if re.fullmatch(r"error code:\s*1010", body.strip(), re.IGNORECASE):
            return " The gateway returned client rejection code 1010."
        media_type = (error.headers.get("Content-Type") or "").partition(";")[0].strip().lower()
        if media_type == "text/html" or body.lstrip().startswith(("<!DOCTYPE", "<html")):
            return " The response was an HTML error page rather than a Resend API error."
        return ""
    if not isinstance(response, dict):
        return ""
    name = response.get("name") or response.get("code")
    message = response.get("message")
    details = []
    if isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,60}", name):
        details.append(name)
    if isinstance(message, str):
        clean = message.replace(api_key, "[redacted]") if api_key else message
        clean = re.sub(r"[\w.+%-]+@[\w.-]+\.[\w-]+", "[email]", clean)
        clean = re.sub(r"(?:re_|whsec_)[A-Za-z0-9_+/=-]+", "[redacted]", clean)
        clean = " ".join(clean.split())[:280]
        if clean:
            details.append(clean)
    return " " + " — ".join(details) if details else ""


def _send(config: DeliveryConfig, dispatch: Dispatch) -> str:
    request = Request(
        "https://api.resend.com/emails", method="POST",
        data=json.dumps(dispatch.payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {config.api_key}", "Content-Type": "application/json",
            "Idempotency-Key": dispatch.idempotency_key,
            "Accept": "application/json", "User-Agent": "followup-agent/1.0",
        },
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=12) as response:
            provider_id = json.load(response).get("id")
    except HTTPError as error:
        try:
            try:
                retry_after = int(error.headers.get("Retry-After", "0"))
            except ValueError:
                retry_after = 0
            detail = _provider_error_detail(error, config.api_key)
        finally:
            error.close()
        raise DeliveryError(
            f"Email provider returned HTTP {error.code}.{detail}",
            error.code in {408, 409, 429} or 500 <= error.code < 600,
            retry_after,
        ) from None
    except (AttributeError, URLError, TimeoutError, ValueError):
        raise DeliveryError("The email provider response could not be confirmed.", True) from None
    if not isinstance(provider_id, str) or not provider_id or len(provider_id) > 255:
        raise DeliveryError("The email provider did not return a message ID.", True)
    return provider_id
