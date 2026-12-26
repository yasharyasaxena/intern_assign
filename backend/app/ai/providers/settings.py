import os

from app.ai.schemas import ClassificationError


def integer_setting(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
        if minimum <= value <= maximum:
            return value
    except ValueError:
        pass
    raise ClassificationError(f"{name} must be an integer between {minimum} and {maximum}")
