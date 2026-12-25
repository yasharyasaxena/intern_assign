import json
import os
import re
from datetime import datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from app.ai.providers import gemini, ollama
from app.ai.schemas import ClassificationError
from app.ai.references import mentions, resolve_statements


TOMORROW_PROMISE = re.compile(
    r"(?:(?:i|we) will |(?:i|we)'ll |will )pay (?:tomorrow|tommorow|tomorow|tommorrow)[.!]?"
)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _provider_request() -> tuple[str, str, str, dict[str, str], int]:
    provider = os.getenv("LLM_PROVIDER", "ollama").strip().lower()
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
) -> tuple[str, dict]:
    reply = " ".join(body.lower().replace("’", "'").split())
    if not thread_invoices and original_invoice is None and len(invoices) == 1:
        original_invoice = invoices[0]["invoice_no"]
    active = {i["invoice_no"] for i in invoices if i.get("status") not in {"READY", "CLOSED", "PAID"}}
    if original_invoice in active and TOMORROW_PROMISE.fullmatch(reply):
        try:
            due = datetime.fromisoformat(received_local).date() + timedelta(days=1)
        except (ValueError, OverflowError):
            pass
        else:
            return "rule:explicit-tomorrow-promise", {
                "statements": [{
                    "reference_type": "original",
                    "invoice_numbers": [original_invoice],
                    "evidence": body,
                    "intent": "promise_to_pay",
                    "promises": [{"amount": None, "date": due.isoformat()}],
                    "dispute_reason": None,
                }],
                "claimed_amount": None,
                "payment_reference": None,
            }
    provider, model, url, headers, timeout = _provider_request()
    contents = {
        "subject": subject[:500],
        "reply": body[:24000],
        "receipt_time_asia_kolkata": received_local,
        "original_invoice": original_invoice,
        "thread_invoices": list(thread_invoices),
        "explicit_invoice_mentions": sorted(mentions(body)),
        "invoice_candidates": invoices,
    }
    serialized = json.dumps(contents, ensure_ascii=False)
    adapter = ollama if provider == "ollama" else gemini
    payload = adapter.payload(model, serialized)
    request = Request(
        url,
        data=json.dumps(payload).encode(),
        method="POST",
        headers=headers,
    )
    try:
        with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
            answer = json.loads(response.read(2 * 1024 * 1024))
        result = adapter.parse(answer)
    except HTTPError as exc:
        raise ClassificationError(
            f"{provider.capitalize()} classifier request failed with HTTP {exc.code}"
        ) from exc
    except (URLError, TimeoutError) as exc:
        raise ClassificationError("Classifier request could not be completed") from exc
    except (AttributeError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise ClassificationError("Classifier returned an invalid response") from exc
    return f"{provider}:{model}", result


def classify_reply(
    *, body: str, subject: str, received_local: str, invoices: list[dict],
    original_invoice: str | None = None, thread_invoices: tuple[str, ...] = (),
) -> tuple[str, dict]:
    if not thread_invoices and original_invoice is None and len(invoices) == 1:
        original_invoice = invoices[0]["invoice_no"]
    model, raw = extract_reply(
        body=body, subject=subject, received_local=received_local, invoices=invoices,
        original_invoice=original_invoice, thread_invoices=thread_invoices,
    )
    return model, resolve_statements(raw, body, invoices, original_invoice, thread_invoices)
