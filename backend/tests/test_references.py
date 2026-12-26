import unittest

from app.ai.references import mentions, resolve_statements
from app.ai.schemas import ClassificationError


A, B, C = "INV-101", "INV-102", "INV-103"
ROWS = [
    {"invoice_no": n, "outstanding": value, "invoice_date": issued, "status": "CHASING"}
    for n, value, issued in [
        (A, "50000", "2026-11-01"), (B, "30000", "2026-12-01"), (C, "20000", "2026-12-05")
    ]
]


def statement(quote, kind, ids, intent="promise_to_pay"):
    return {"intent": intent, "reference_type": kind, "evidence": quote,
            "invoice_numbers": ids, "dispute_reason": None,
            "promises": [{"amount": None, "date": "2026-12-26"}] if intent == "promise_to_pay" else []}


def resolve(body, *parts, rows=ROWS, original=A):
    return resolve_statements({"statements": list(parts)}, body, rows, original)


def pairs(result):
    return {(x["invoice_no"], x["intent"]) for x in result["invoices"]}


def structured(quote, kind, scope, targets, *, selector=None, count=None,
               excluded=(), value=None, intent="promise_to_pay"):
    return {
        **statement(quote, kind, targets, intent), "scope": scope,
        "expected_count": count, "excluded_invoice_numbers": list(excluded),
        "selector_evidence": selector, "reference_value": value,
    }


class ReferenceTests(unittest.TestCase):
    def test_structured_invoice_count_is_distinct_from_payment_duration(self):
        body = "Will pay all invoices in three days"
        group = structured(body, "group", "all_active", [A, B], selector="all invoices")
        self.assertEqual(pairs(resolve(body, group, rows=ROWS[:2])),
                         {(A, "promise_to_pay"), (B, "promise_to_pay")})
        body = "Will pay all four invoices tomorrow"
        group = structured(body, "group", "all_active", [A, B, C],
                           selector="all four invoices", count=4)
        self.assertFalse(pairs(resolve(body, group)))

    def test_structured_group_cannot_omit_an_exclusion(self):
        body = "Will pay all invoices except INV-103. Thanks."
        partial = structured("Will pay all invoices", "group", "all_active",
                             [A, B, C], selector="all invoices")
        courtesy = structured("Thanks.", "original", "original", [A], intent="other")
        result = resolve(body, partial, courtesy)
        self.assertFalse(result["statements"][0]["invoice_numbers"])
        full = structured("Will pay all invoices except INV-103.", "group", "all_active",
                          [A, B], selector="all invoices except INV-103", excluded=[C])
        self.assertEqual(pairs(resolve(body, full, courtesy)),
                         {(A, "promise_to_pay"), (B, "promise_to_pay")})

    def test_structured_selectors_cannot_invent_group_or_expand_singular_other(self):
        body = "Will pay tomorrow."
        fabricated = structured(body, "group", "all_active", [A, B, C], selector=body, count=3)
        self.assertFalse(pairs(resolve(body, fabricated)))
        body = "Will pay the other invoice tomorrow."
        expanded = structured(body, "relative", "other_active", [B, C],
                              selector="the other invoice")
        self.assertFalse(pairs(resolve(body, expanded)))

    def test_structured_other_active_can_describe_both_verified_invoices(self):
        body = "Will clear this along with the other one."
        part = structured(body, "group", "other_active", [A, B],
                          selector="this along with the other one", count=2)
        self.assertEqual(pairs(resolve(body, part, rows=ROWS[:2])),
                         {(A, "promise_to_pay"), (B, "promise_to_pay")})
        self.assertFalse(pairs(resolve(body, part)))

    def test_other_statement_attribution_allows_unquoted_unrelated_negation(self):
        quote = "Please send this to our new AP address."
        part = structured(quote, "original", "original", [A], intent="other")
        self.assertEqual(pairs(resolve(quote + " The old one is not monitored.", part)),
                         {(A, "other")})
        self.assertFalse(pairs(resolve(quote + " We are discussing INV-102.", part)))

    def test_structured_corrected_id_requires_supported_exclusion(self):
        body = "Not INV-101, I meant INV-102"
        intended = structured(body, "explicit", "explicit", [B], excluded=[A])
        incorrect = structured(body, "explicit", "explicit", [A], excluded=[B])
        self.assertEqual(pairs(resolve(body, intended)), {(B, "promise_to_pay")})
        self.assertFalse(pairs(resolve(body, incorrect)))

    def test_structured_amount_selector_requires_unique_match_and_quoted_amount(self):
        body = "The INR 30,000 invoice has already been paid."
        claim = structured(body, "relative", "outstanding_amount", [B], value="30000",
                           selector="INR 30,000 invoice", intent="payment_claim")
        self.assertEqual(pairs(resolve(body, claim)), {(B, "payment_claim")})
        self.assertFalse(pairs(resolve(body, {**claim, "reference_value": "20000", "invoice_numbers": [C]})))
        self.assertFalse(pairs(resolve(body, claim, rows=[*ROWS[:2], {**ROWS[2], "outstanding": "30000"}])))

    def test_structured_previous_statement_needs_adjacent_verified_reference(self):
        claim = structured("Paid INV-102", "explicit", "explicit", [B], intent="payment_claim")
        balance = structured("Remaining next month.", "relative", "previous", [B], selector="Remaining")
        result = resolve("Paid INV-102. Remaining next month.", claim, balance)
        self.assertEqual(pairs(result), {(B, "payment_claim"), (B, "promise_to_pay")})
        repeated = structured("Remaining next month.", "explicit", "explicit", [B], count=1)
        result = resolve("Paid INV-102. Remaining next month.", claim, repeated)
        self.assertEqual(pairs(result), {(B, "payment_claim"), (B, "promise_to_pay")})
        result = resolve("Paid INV-102. Regarding the other account. Remaining next month.", claim, balance)
        self.assertEqual(pairs(result), {(B, "payment_claim")})

    def test_production_rejects_legacy_output(self):
        body = "Will pay tomorrow."
        with self.assertRaisesRegex(ClassificationError, "structured invoice reference"):
            resolve_statements({"statements": [statement(body, "original", [A])]},
                               body, ROWS, A, require_structured=True)

    def test_informal_formats(self):
        for ids in ("INV101 and INV102", "INV 101 and INV 102", "Invoice #101 and #102",
                    "101 & 102", "INV-101 and 102", "both 101 and 102"):
            with self.subTest(ids=ids):
                text = f"Will pay {ids} tomorrow"
                result = resolve(text, statement(text, "explicit", [A, B]))
                self.assertEqual(pairs(result), {(A, "promise_to_pay"), (B, "promise_to_pay")})
        self.assertEqual(mentions("Invoice #101 and #102"), {A, B})
        self.assertEqual(mentions("INV101 and INV 102"), {A, B})

    def test_ordinary_reply_never_expands(self):
        body = "Will pay tomorrow."
        result = resolve(body, statement(body, "original", [B]), original=B)
        self.assertEqual(pairs(result), {(B, "promise_to_pay")})
        self.assertEqual(result["invoices"][0]["promises"][0]["date"], "2026-12-26")
        self.assertEqual(pairs(resolve(body, statement(body, "original", [A, B]))), {(A, "promise_to_pay")})
        self.assertFalse(pairs(resolve(body, statement(body, "original", [A]), original=None)))

    def test_group_wording(self):
        for text in ("Will clear all pending dues by Friday", "Will settle everything tomorrow",
                     "We will clear the entire outstanding balance", "Payment for all three bills will be made soon",
                     "We will pay the complete outstanding amount on Monday",
                     "Please consider this applicable to every pending invoice"):
            with self.subTest(text=text):
                result = resolve(text, statement(text, "group", [A, B, C]))
                self.assertEqual({n for n, _ in pairs(result)}, {A, B, C})

    def test_mixed_intents(self):
        for first, second, kind, targets in [
            ("I have paid 101", "will clear 102 tomorrow", "explicit", [B]),
            ("I have already paid this one", "The other two will be paid tomorrow", "relative", [B, C]),
        ]:
            with self.subTest(first=first):
                result = resolve(first + ". " + second,
                                 statement(first, "original" if "this" in first else "explicit", [A], "payment_claim"),
                                 statement(second, kind, targets))
                self.assertEqual(pairs(result), {(A, "payment_claim")} | {(n, "promise_to_pay") for n in targets})

    def test_explicit_does_not_override_original(self):
        for intent, text in [("payment_claim", "INV-102 has already been paid"),
                             ("dispute", "INV-102 is incorrect")]:
            original = "I will pay this invoice tomorrow"
            result = resolve(original + ". " + text, statement(original, "original", [A]),
                             statement(text, "explicit", [B], intent))
            self.assertEqual(pairs(result), {(A, "promise_to_pay"), (B, intent)})

    def test_exclusions_and_corrections(self):
        for body, kind, targets in [("Will clear all invoices except INV-103 tomorrow", "relative", [A, B]),
                                    ("Not INV-101, I meant INV-102", "explicit", [B])]:
            self.assertEqual({n for n, _ in pairs(resolve(body, statement(body, kind, targets)))}, set(targets))
            self.assertFalse(pairs(resolve(body, statement(body, "explicit", [C]))))
        self.assertFalse(pairs(resolve("All except INV-103", statement("INV-103", "explicit", [C]))))

    def test_unique_amount_and_date_references(self):
        text = "The \u20b930,000 invoice has already been paid."
        claim = statement(text, "relative", [B], "payment_claim")
        self.assertEqual(pairs(resolve(text, claim)), {(B, "payment_claim")})
        tied = [ROWS[0], ROWS[1], {**ROWS[2], "outstanding": "30000"}]
        self.assertFalse(pairs(resolve(text, claim, rows=tied)))
        first = "The November invoice is incorrect"
        second = "I will pay the December invoices tomorrow"
        result = resolve(first + ", but " + second, statement(first, "relative", [A], "dispute"),
                         statement(second, "relative", [B, C]))
        self.assertEqual(pairs(result), {(A, "dispute"), (B, "promise_to_pay"), (C, "promise_to_pay")})
        body = "Will clear the oldest invoice"
        self.assertEqual(pairs(resolve(body, statement(body, "relative", [A]))), {(A, "promise_to_pay")})
        self.assertFalse(pairs(resolve(body, statement(body, "relative", [A]),
                                       rows=[ROWS[0], {**ROWS[1], "invoice_date": "2026-11-01"}])))

    def test_unresolved_subset_never_defaults(self):
        for text in ("Will pay one of them tomorrow", "I will pay one of the remaining invoices tomorrow",
                     "Will clear both invoices", "Will pay the other one"):
            for kind in ("original", "ambiguous", "relative", "group"):
                with self.subTest(text=text, kind=kind):
                    self.assertFalse(pairs(resolve(text, statement(text, kind, [A]))))

    def test_ambiguous_statement_does_not_erase_a_clear_one(self):
        first = "I have already paid INV-101"
        second = "will pay one of the others tomorrow"
        result = resolve(first + " and " + second, statement(first, "explicit", [A], "payment_claim"),
                         statement(second, "ambiguous", []))
        self.assertEqual(pairs(result), {(A, "payment_claim")})
        self.assertEqual(result["statements"][1]["reference_type"], "ambiguous")

    def test_unknown_inactive_and_invented_references(self):
        with self.assertRaises(ClassificationError):
            resolve("Already paid INV-999", statement("Already paid INV-999", "explicit", ["INV-999"]))
        self.assertFalse(pairs(resolve("Noted", statement("Will pay", "original", [A]))))
        for status in ("READY", "PAID", "CLOSED"):
            self.assertFalse(pairs(resolve("Pay INV-101", statement("Pay INV-101", "explicit", [A]),
                                           rows=[{**ROWS[0], "status": status}, ROWS[1]])))

    def test_incomplete_evidence_and_inconsistent_group_size(self):
        for body, quote, kind, ids in [
            ("All except INV-102", "All", "group", [A, B]),
            ("Will pay one of them tomorrow", "Will pay", "original", [A]),
            ("Will pay all three bills", "Will pay all three bills", "group", [A, B]),
            ("Will pay the other two", "Will pay the other two", "relative", [B]),
            ("Pay the 30000 invoice", "Pay the 30000 invoice", "original", [A]),
        ]:
            with self.subTest(body=body):
                self.assertFalse(pairs(resolve(body, statement(quote, kind, ids), rows=ROWS[:2])))

    def test_claim_total_never_transfers_from_ambiguous_statement(self):
        text = "Paid INV-101 and paid one of the others"
        analysis = resolve_statements({
            "claimed_amount": "50000", "payment_reference": "NEFT123",
            "statements": [
                statement("Paid INV-101", "explicit", [A], "payment_claim"),
                statement("paid one of the others", "ambiguous", [], "payment_claim"),
            ],
        }, text, ROWS, A)
        self.assertEqual(pairs(analysis), {(A, "payment_claim")})
        self.assertIsNone(analysis["claimed_amount"])
        self.assertIsNone(analysis["payment_reference"])

    def test_compatible_instalments_merge_in_order(self):
        first = statement("Will pay 5000 tomorrow", "original", [A])
        first["promises"] = [{"amount": "5000", "date": "2026-12-26"}]
        second = statement("and close the balance in January", "original", [A])
        second["promises"] = [{"amount": "remaining", "date": "2027-01-10"}]
        body = first["evidence"] + " " + second["evidence"]
        result = resolve(body, first, second)
        self.assertEqual(len(result["invoices"]), 1)
        self.assertEqual(result["invoices"][0]["promises"], first["promises"] + second["promises"])
        first["promises"][0]["amount"] = "remaining"
        with self.assertRaises(ClassificationError):
            resolve(body, first, second)

    def test_balance_clause_inherits_only_an_adjacent_verified_target(self):
        claim = statement("Paid against INV-102", "explicit", [B], "payment_claim")
        balance = statement("Balance by month end", "explicit", [B])
        body = claim["evidence"] + ". " + balance["evidence"]
        result = resolve(body, claim, balance)
        self.assertEqual(pairs(result), {(B, "payment_claim"), (B, "promise_to_pay")})
        result = resolve(body.replace(". ", ". Regarding INV-103. "), claim, balance)
        self.assertEqual(pairs(result), {(B, "payment_claim")})

    def test_this_invoice_without_a_number_requires_original(self):
        body = "This invoice is not on our books."
        part = statement(body, "explicit", [A], "dispute")
        self.assertEqual(pairs(resolve(body, part)), {(A, "dispute")})
        self.assertFalse(pairs(resolve(body, part, original=B)))
        self.assertFalse(pairs(resolve(body, part, original=None)))

    def test_along_with_other_one_requires_exactly_two_active_invoices(self):
        body = "Will clear this along with the other one."
        part = statement(body, "group", [A, B])
        self.assertEqual(pairs(resolve(body, part, rows=ROWS[:2])),
                         {(A, "promise_to_pay"), (B, "promise_to_pay")})
        self.assertFalse(pairs(resolve(body, part)))

    def test_only_verified_group_can_supply_implicit_group_scope(self):
        body = "Payment released today."
        part = statement(body, "group", [A, B], "payment_claim")
        self.assertFalse(pairs(resolve(body, part)))
        result = resolve_statements({"statements": [part]}, body, ROWS, None, (A, B))
        self.assertEqual(pairs(result), {(A, "payment_claim"), (B, "payment_claim")})

    def test_courtesy_does_not_add_a_second_invoice_intent(self):
        body = "Will pay tomorrow. Thanks."
        result = resolve(body, statement("Will pay tomorrow", "original", [A]),
                         statement("Thanks.", "original", [A], "other"))
        self.assertEqual(pairs(result), {(A, "promise_to_pay")})
        self.assertEqual(len(result["statements"]), 2)

    def test_multiple_dispute_reasons_and_verbatim_symbol_recovery(self):
        body = "Stock missing. Temperature above -18\u00b0C."
        a = statement("Stock missing.", "original", [A], "dispute")
        b = statement("Temperature above -18\x00C.", "original", [A], "dispute")
        for part in (a, b):
            part["dispute_reason"] = part["evidence"]
        result = resolve(body, a, b)
        self.assertEqual(result["invoices"][0]["dispute_reason"], body.replace(". ", ".\n"))
        self.assertEqual(result["statements"][1]["evidence"], "Temperature above -18\u00b0C.")
        with self.assertRaises(ClassificationError):
            resolve("Temperature above -180C.", b)
