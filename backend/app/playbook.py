"""Validation and deterministic rendering for the supplied follow-up playbook."""

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from string import Formatter


@dataclass(frozen=True)
class Step:
    step: int
    day: int
    subject: str
    body: str
    name: str | None = None


@dataclass(frozen=True)
class Playbook:
    steps: tuple[Step, ...]
    day_seconds: int
    grace_days: int

    @classmethod
    def parse(cls, raw: dict, day_seconds: int, grace_days: int) -> "Playbook":
        if type(day_seconds) is not int or day_seconds < 1:
            raise ValueError("PLAYBOOK_DAY_SECONDS must be a positive integer.")
        if type(grace_days) is not int or grace_days < 1:
            raise ValueError("FINAL_GRACE_DAYS must be a positive integer.")
        if not isinstance(raw, dict) or not isinstance(raw.get("steps"), list):
            raise ValueError("Playbook must contain a list of steps.")
        steps = []
        for row in raw["steps"]:
            required = {"step", "day", "subject", "body"}
            if not isinstance(row, dict) or not required <= row.keys() <= required | {"name"}:
                raise ValueError("Each playbook step needs step, day, subject and body.")
            step = Step(**row)
            if type(step.step) is not int or step.step != len(steps) + 1:
                raise ValueError("Playbook step numbers must start at one and be sequential.")
            if type(step.day) is not int or (
                step.day <= steps[-1].day if steps else step.day != 0
            ):
                raise ValueError("Playbook days must start at zero and strictly increase.")
            _validate_template(step.subject)
            _validate_template(step.body)
            if step.name is not None and not isinstance(step.name, str):
                raise ValueError("Playbook step names must be text.")
            if any(char in step.subject for char in ("\r", "\n")):
                raise ValueError("Playbook subjects must fit on one line.")
            steps.append(step)
        if not steps:
            raise ValueError("Playbook must contain at least one step.")
        return cls(tuple(steps), day_seconds, grace_days)

    @classmethod
    def load(cls, path: Path, day_seconds: int, grace_days: int) -> "Playbook":
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as error:
            raise ValueError("Could not read the playbook JSON.") from error
        return cls.parse(raw, day_seconds, grace_days)

    def snapshot(self) -> dict:
        return {
            "steps": [asdict(step) for step in self.steps],
            "day_seconds": self.day_seconds,
            "grace_days": self.grace_days,
        }

    @classmethod
    def from_snapshot(cls, snapshot: dict) -> "Playbook":
        return cls.parse(snapshot, snapshot["day_seconds"], snapshot["grace_days"])

    def gap_after(self, sent: int) -> int:
        if sent == len(self.steps):
            return self.grace_days * self.day_seconds
        previous_day = self.steps[sent - 1].day if sent else 0
        return (self.steps[sent].day - previous_day) * self.day_seconds


def _validate_template(template: str) -> None:
    if not isinstance(template, str) or not template.strip():
        raise ValueError("Playbook subject and body must contain text.")
    allowed = {"invoice_no", "contact_name", "amount_inr", "due_date"}
    for _, field, spec, conversion in Formatter().parse(template):
        if field is not None and (field not in allowed or spec or conversion):
            raise ValueError("Playbook contains an unsupported template field.")
