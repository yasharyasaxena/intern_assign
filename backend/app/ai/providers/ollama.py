import json
import os
from urllib.parse import urlsplit

from app.ai.prompts import POLICY
from app.ai.providers.settings import integer_setting
from app.ai.schemas import ClassificationError, SCHEMA


OLLAMA_MODEL_DEFAULT = "qwen3.5:4b"


def request_config() -> tuple[str, str, str, dict[str, str], int]:
    headers = {"Content-Type": "application/json"}
    base = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").strip().rstrip("/")
    try:
        url = urlsplit(base)
        if (url.scheme not in {"http", "https"} or not url.hostname or url.username
                or url.password or url.query or url.fragment):
            raise ValueError()
    except ValueError as exc:
        raise ClassificationError("OLLAMA_BASE_URL must be an HTTP(S) server URL") from exc
    model = os.getenv("OLLAMA_MODEL", "").strip() or OLLAMA_MODEL_DEFAULT
    return (
        "ollama", model, f"{base}/api/chat", headers,
        integer_setting("LLM_OLLAMA_TIMEOUT_SECONDS", 120, 1, 240),
    )


def context_size() -> int:
    return integer_setting("LLM_OLLAMA_CONTEXT_SIZE", 8192, 2048, 262144)


def usage(answer: dict) -> tuple[int | None, int | None]:
    return answer.get("prompt_eval_count"), answer.get("eval_count")


def payload(model: str, serialized: str) -> dict:
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": POLICY},
            {"role": "user", "content": serialized},
        ],
        "stream": False,
        "think": False,
        "format": SCHEMA,
        "options": {"temperature": 0, "num_ctx": context_size()},
    }


def parse(answer: dict) -> dict:
    if answer.get("done") is not True or answer.get("done_reason") not in (None, "stop"):
        raise ClassificationError("Ollama returned an incomplete response")
    return json.loads(answer["message"]["content"])
