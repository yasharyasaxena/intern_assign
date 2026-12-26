import json
import math
import os
import re
from dataclasses import dataclass
from email.utils import parseaddr
from pathlib import Path

from app.email.outbound.playbook import Playbook


ADDRESS = re.compile(r"[^@\s<>,]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")


@dataclass(frozen=True)
class DeliveryConfig:
    sender: str
    inbound_domain: str
    api_key: str
    inboxes: dict[str, str]
    daily_limit: int
    requests_per_second: int
    playbook: Playbook

    @property
    def recipient_source(self) -> str:
        return "test" if self.inboxes else "csv"

    def recipient(self, name: str, contact_email: str) -> str | None:
        if self.inboxes:
            return self.inboxes.get(name)
        return contact_email if valid_recipient(contact_email) else None


def _address(value: str) -> re.Match[str] | None:
    return ADDRESS.fullmatch(value) if len(value) <= 254 else None


def valid_recipient(value: str) -> bool:
    match = _address(value)
    if not match:
        return False
    domain = match[1].lower()
    return domain not in {"example.com", "example.net", "example.org"} and not domain.endswith(
        (".example", ".invalid", ".test", ".localhost")
    )


def get_inbox_map() -> dict[str, str]:
    try:
        inboxes = json.loads(os.environ.get("TEST_INBOX_MAP", "").strip() or "{}")
    except ValueError as error:
        raise ValueError("TEST_INBOX_MAP must contain a JSON object.") from error
    if not isinstance(inboxes, dict):
        raise ValueError("TEST_INBOX_MAP must contain a JSON object.")
    for name, value in inboxes.items():
        if not name.strip() or not isinstance(value, str):
            raise ValueError("Every inbox mapping needs a customer name and email address.")
        if not valid_recipient(value):
            raise ValueError("Inbox mappings must use controlled, routable addresses.")
    return inboxes


def _positive_env(name: str, default: int, maximum: int = 2_147_483_647) -> int:
    try:
        value = int(os.environ.get(name, default))
    except ValueError as error:
        raise ValueError(f"{name} must be a positive integer.") from error
    if not 1 <= value <= maximum:
        raise ValueError(f"{name} must be between 1 and {maximum}.")
    return value


def delivery_config() -> DeliveryConfig:
    if os.environ.get("EMAIL_MODE", "disabled").lower() != "resend":
        raise ValueError("Set EMAIL_MODE=resend to enable live delivery.")
    sender = os.environ.get("EMAIL_FROM", "")
    inbound = os.environ.get("INBOUND_DOMAIN", "")
    key = os.environ.get("RESEND_API_KEY", "")
    if any(char in sender for char in "\r\n") or not _address(parseaddr(sender)[1]):
        raise ValueError("Set EMAIL_FROM to a verified sender address.")
    if not _address(f"test@{inbound}"):
        raise ValueError("Set INBOUND_DOMAIN to the Resend receiving domain.")
    if not key.strip():
        raise ValueError("Set RESEND_API_KEY before enabling delivery.")
    return DeliveryConfig(
        sender, inbound, key, get_inbox_map(),
        _positive_env("EMAIL_DAILY_LIMIT", 100),
        _positive_env("EMAIL_REQUESTS_PER_SECOND", 2, 20),
        configured_playbook(),
    )


def configured_playbook() -> Playbook:
    return Playbook.load(
        Path(os.environ.get("PLAYBOOK_PATH", "/data/playbook.json")),
        _positive_env("PLAYBOOK_DAY_SECONDS", 86400),
        _positive_env("FINAL_GRACE_DAYS", 1),
    )


def scheduler_interval() -> float:
    interval = float(os.getenv("SCHEDULER_INTERVAL_SECONDS", "5"))
    if not math.isfinite(interval) or interval <= 0:
        raise ValueError("SCHEDULER_INTERVAL_SECONDS must be positive")
    return interval
