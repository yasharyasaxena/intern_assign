INTENTS = {"promise_to_pay", "dispute", "payment_claim", "other"}
SCOPES = {
    "original", "explicit", "thread", "all_active", "other_active",
    "oldest", "invoice_month", "outstanding_amount", "previous", "unresolved",
}
SELECTOR_FIELDS = {
    "scope", "expected_count", "excluded_invoice_numbers", "reference_value", "selector_evidence",
}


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
                    "scope": {"type": "string", "enum": sorted(SCOPES)},
                    "expected_count": {"type": ["integer", "null"]},
                    "excluded_invoice_numbers": _array(_STRING),
                    "reference_value": _NULLABLE_STRING,
                    "selector_evidence": _NULLABLE_STRING,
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
