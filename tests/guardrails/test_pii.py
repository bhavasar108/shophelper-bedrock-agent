"""Step 5: the PII masker (agent/core/guardrails/pii.py)."""

import pytest

from agent.core.data_loader import load_all
from agent.core.guardrails.pii import mask_pii, mask_text


@pytest.mark.parametrize("text, expected", [
    # emails: first letter and domain kept (SPEC section 8)
    ("mail priya.testwood@example.com now", "mail p•••@example.com now"),
    ("A.B+tag@mail.example.co.uk", "A•••@mail.example.co.uk"),
    # phones
    ("call +1-555-0100", "call [phone]"),
    ("call +1 (217) 555-0100.", "call [phone]."),
    ("call (217) 555-0100", "call [phone]"),
    ("call 217-555-0100 or 217.555.0101", "call [phone] or [phone]"),
    ("call 555-0100", "call [phone]"),
    # street addresses
    ("ship to 100 Maple Ave, Springfield", "ship to [address], Springfield"),
    ("at 42 North Elm Street Apt 3B please", "at [address] please"),
    ("261 Aspen Dr.", "[address]"),
    # card numbers: only when they pass the Luhn check
    ("card 4242 4242 4242 4242 used", "card [card] used"),
    ("card 4111-1111-1111-1111", "card [card]"),
])
def test_masks_pii(text, expected):
    assert mask_text(text) == expected


@pytest.mark.parametrize("text", [
    "Order O-10021 shipped 2026-12-02T08:34:00+00:00",
    "Total 1153.00, shipping 7.95, $1,000 daily cap",
    "Tracking 7777MOCK48474661 via FedEx",
    "1Z999AA10123456784",
    "4242 4242 4242 4241",                 # fails Luhn: not a card
    "Paid with visa ending 4242",          # last 4 alone is allowed (SPEC section 8)
    "Customer reported lamp base cracked (photo on file).",
    "3 items, line 2, qty 10",
])
def test_leaves_ordinary_text_alone(text):
    assert mask_text(text) == text


def test_mask_pii_walks_nested_values_and_keeps_non_strings():
    value = {"a": ["x@example.com", {"phone": "+1-555-0100"}], "n": 3, "ok": True, "none": None}
    assert mask_pii(value) == {"a": ["x•••@example.com", {"phone": "[phone]"}], "n": 3, "ok": True, "none": None}


def test_every_mock_customers_pii_is_masked():
    # The real formats in customers.json, all 25 customers.
    for c in load_all().customers.values():
        masked = mask_text(f"{c.email} / {c.phone} / {c.address.street}")
        assert c.email not in masked
        assert c.phone not in masked
        assert c.address.street not in masked
