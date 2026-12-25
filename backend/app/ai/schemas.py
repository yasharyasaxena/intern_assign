INTENTS = {"promise_to_pay", "dispute", "payment_claim", "other"}


class ClassificationError(RuntimeError):
    pass


def _object(properties: dict) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
        "required": list(properties),
    }


def _array(items: dict) -> dict:
    return {"type": "array", "items": items}


_STRING = {"type": "string"}
_NULLABLE_STRING = {"type": ["string", "null"]}
SCHEMA = _object(
    {
        "statements": _array(
            _object(
                {
                    "reference_type": {"type": "string", "enum": [
                        "original", "explicit", "group", "relative", "ambiguous",
                    ]},
                    "invoice_numbers": _array(_STRING),
                    "evidence": _STRING,
                    "intent": {"type": "string", "enum": sorted(INTENTS)},
                    "promises": _array(
                        _object(
                            {
                                "amount": _NULLABLE_STRING,
                                "date": _NULLABLE_STRING,
                            }
                        )
                    ),
                    "dispute_reason": _NULLABLE_STRING,
                }
            )
        ),
        "claimed_amount": _NULLABLE_STRING,
        "payment_reference": _NULLABLE_STRING,
    }
)
