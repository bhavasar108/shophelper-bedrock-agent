"""PII masking for tool output (Phase 1, Step 5).

Tools call mask_pii() on what they return, so personal data that slipped into a free-text
field (an order note, say) never reaches the model. Step 15 reuses the same masker on the
model's answer, before the customer sees it (the local stand-in for the Bedrock Guardrails
sensitive-information filter, L1_pii).

What gets masked, in any string:
- email addresses  -> first letter kept:   priya.testwood@example.com -> p•••@example.com
- phone numbers    -> [phone]              +1-555-0100, (217) 555-0100, 555-0100
- street addresses -> [address]            100 Maple Ave
- card numbers     -> [card]               13-19 digits that pass the Luhn check

Masking is pattern-based, so it can miss unusual formats. That's why it is one layer of
several: the tools also never put customer records in their output in the first place.
"""

from __future__ import annotations

import re
from typing import Any

BULLETS = "•••"

_EMAIL = re.compile(r"(?<![\w.+-])([A-Za-z0-9])[A-Za-z0-9._%+-]*@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")

_PHONE = re.compile(
    r"(?<![\w-])(?:"
    r"\+\d{1,3}[\s.-]?(?:\(?\d{2,4}\)?[\s.-]?){1,3}\d{4}"   # +1-555-0100, +1 (217) 555-0100
    r"|\(?\d{3}\)?[\s.-]?\d{3}[\s.-]\d{4}"                  # (217) 555-0100, 217-555-0100
    r"|\d{3}[\s.-]\d{4}"                                    # 555-0100
    r")(?![\w-])"
)

_STREET_SUFFIX = (r"Avenue|Ave|Street|St|Road|Rd|Boulevard|Blvd|Drive|Dr|Lane|Ln|Way|Court|Ct"
                  r"|Place|Pl|Terrace|Ter|Parkway|Pkwy|Circle|Cir|Highway|Hwy")
_ADDRESS = re.compile(
    rf"\b\d{{1,6}}\s+(?:[A-Z][A-Za-z]*\.?\s+){{1,4}}(?:{_STREET_SUFFIX})\b\.?"
    r"(?:,?\s*(?:Apt|Unit|Suite|#)\.?\s*\w+)?"
)

_CARD = re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])")


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def _mask_card(m: re.Match) -> str:
    digits = re.sub(r"\D", "", m.group(0))
    return "[card]" if _luhn_ok(digits) else m.group(0)


def mask_text(text: str) -> str:
    """Mask PII in one string. Text without PII comes back unchanged."""
    text = _CARD.sub(_mask_card, text)      # before phones: a card number contains phone-like runs
    text = _EMAIL.sub(lambda m: f"{m.group(1)}{BULLETS}@{m.group(2)}", text)
    text = _ADDRESS.sub("[address]", text)
    text = _PHONE.sub("[phone]", text)
    return text


def mask_pii(value: Any) -> Any:
    """Mask PII in every string inside a JSON-like value (dicts, lists, strings).

    Dict keys and non-string values (numbers, booleans, None) are left alone.
    """
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, dict):
        return {k: mask_pii(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_pii(v) for v in value]
    return value
