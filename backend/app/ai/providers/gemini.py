import json
import os
import re

from app.ai.prompts import POLICY
from app.ai.providers.settings import integer_setting
from app.ai.schemas import ClassificationError, SCHEMA


GEMINI_MODEL_DEFAULT = "gemini-3.5-flash-lite"


def request_config() -> tuple[str, str, str, dict[str, str], int]:
    headers = {"Content-Type": "application/json"}
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        raise ClassificationError("GEMINI_API_KEY is not configured")
    model = os.getenv("GEMINI_MODEL", "").strip() or GEMINI_MODEL_DEFAULT
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,90}", model):
        raise ClassificationError("GEMINI_MODEL must be a model ID without the models/ prefix")
    headers["x-goog-api-key"] = key
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    return "gemini", model, url, headers, integer_setting("LLM_GEMINI_TIMEOUT_SECONDS", 45, 1, 240)


def usage(answer: dict) -> tuple[int | None, int | None]:
    counts = answer.get("usageMetadata") or {}
    return counts.get("promptTokenCount"), counts.get("candidatesTokenCount")


def payload(model: str, serialized: str) -> dict:
    return {
        "systemInstruction": {"parts": [{"text": POLICY}]},
        "contents": [{"role": "user", "parts": [{"text": serialized}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseJsonSchema": SCHEMA,
        },
    }


def parse(answer: dict) -> dict:
    candidates = answer.get("candidates") or []
    if not candidates or candidates[0].get("finishReason") != "STOP":
        raise ClassificationError("Gemini returned an incomplete or blocked response")
    parts = candidates[0]["content"]["parts"]
    return json.loads("".join(part.get("text", "") for part in parts if not part.get("thought")))
