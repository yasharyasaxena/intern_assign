import json
import logging
import os
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from app.ai.providers import gemini, ollama
from app.ai.providers.settings import integer_setting
from app.ai.schemas import ClassificationError
from app.ai.references import mentions, resolve_statements

logger = logging.getLogger(__name__)


class ClassificationRequestError(ClassificationError):
    def __init__(self, message: str, *, retryable=False, retry_after=0.0, invalid_response=False):
        super().__init__(message)
        self.retryable = retryable or invalid_response
        self.retry_after = retry_after
        self.invalid_response = invalid_response


def _retry_delay(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        return min(max(0, int(value)), 86400)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
            return min(max(0, (when - datetime.now(UTC)).total_seconds()), 86400)
        except (TypeError, ValueError, OverflowError):
            return 0.0


def _original(invoices, original_invoice, thread_invoices):
    if not thread_invoices and original_invoice is None and len(invoices) == 1:
        return invoices[0]["invoice_no"]
    return original_invoice


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _provider_request() -> tuple[str, str, str, dict[str, str], int]:
    provider = (os.getenv("LLM_PROVIDER") or "gemini").strip().lower()
    if provider == "ollama":
        return ollama.request_config()
    if provider == "gemini":
        return gemini.request_config()
    raise ClassificationError("LLM_PROVIDER must be ollama or gemini")


def classifier_identity() -> str:
    provider, model, _, _, _ = _provider_request()
    return f"{provider}:{model}"


def extract_reply(
    *,
    body: str,
    subject: str,
    received_local: str,
    invoices: list[dict],
    original_invoice: str | None = None,
    thread_invoices: tuple[str, ...] = (),
    metrics: dict | None = None,
) -> tuple[str, dict]:
    original_invoice = _original(invoices, original_invoice, thread_invoices)
    try:
        provider, model, url, headers, timeout = _provider_request()
        max_input = integer_setting("LLM_MAX_INPUT_BYTES", 24000, 1024, 200000)
    except ClassificationError as exc:
        raise ClassificationRequestError(str(exc)) from exc
    contents = {
        "subject": subject,
        "reply": body,
        "receipt_time_asia_kolkata": received_local,
        "original_invoice": original_invoice,
        "thread_invoices": list(thread_invoices),
        "explicit_invoice_mentions": sorted(mentions(body)),
        "invoice_candidates": invoices,
    }
    serialized = json.dumps(contents, ensure_ascii=False, separators=(",", ":"))
    adapter = ollama if provider == "ollama" else gemini
    try:
        payload = adapter.payload(model, serialized)
    except ClassificationError as exc:
        raise ClassificationRequestError(str(exc)) from exc
    size = len(serialized.encode())
    # Ollama can truncate context. Bound input by UTF-8 bytes and reserve room for generation.
    if provider == "ollama":
        system_size = len(payload["messages"][0]["content"].encode())
        max_input = min(max_input, payload["options"]["num_ctx"] - system_size - 2048)
    if size > max_input:
        raise ClassificationRequestError("Reply and invoice context exceed the classifier input budget")
    request = Request(
        url,
        data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(),
        method="POST",
        headers=headers,
    )
    attempt = {"provider": provider, "model": model, "request_count": 1,
               "input_tokens": None, "output_tokens": None, "outcome": "error"}
    started = monotonic()
    try:
        with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
            answer = json.loads(response.read(2 * 1024 * 1024))
        attempt["input_tokens"], attempt["output_tokens"] = adapter.usage(answer)
        result = adapter.parse(answer)
    except HTTPError as exc:
        raise ClassificationRequestError(
            f"{provider.capitalize()} classifier request failed with HTTP {exc.code}",
            retryable=exc.code in (408, 429) or 500 <= exc.code < 600,
            retry_after=_retry_delay(exc.headers.get("Retry-After") if exc.headers else None),
        ) from exc
    except (URLError, OSError) as exc:
        raise ClassificationRequestError("Classifier request could not be completed", retryable=True) from exc
    except (ClassificationError, AttributeError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise ClassificationRequestError("Classifier returned an invalid response", invalid_response=True) from exc
    else:
        attempt["outcome"] = "success"
    finally:
        attempt["duration_ms"] = round(1000 * (monotonic() - started), 2)
        if metrics is not None:
            metrics.update(attempt)
        logger.info("Classifier request %s", attempt)
    return f"{provider}:{model}", result


def classify_reply(
    *, body: str, subject: str, received_local: str, invoices: list[dict],
    original_invoice: str | None = None, thread_invoices: tuple[str, ...] = (),
) -> tuple[str, dict]:
    original_invoice = _original(invoices, original_invoice, thread_invoices)
    model, raw = extract_reply(
        body=body, subject=subject, received_local=received_local, invoices=invoices,
        original_invoice=original_invoice, thread_invoices=thread_invoices,
    )
    try:
        analysis = resolve_statements(
            raw, body, invoices, original_invoice, thread_invoices, require_structured=True,
        )
    except ClassificationError as exc:
        raise ClassificationRequestError(str(exc), invalid_response=True) from exc
    return model, analysis
