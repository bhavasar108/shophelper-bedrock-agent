"""Step 6: the HMAC confirmation token."""

import base64
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from agent.core.tokens import (
    SECRET_ENV,
    TOKEN_TTL,
    TokenError,
    TokenErrorCode,
    TokenSigner,
)

SECRET = "test-secret-" + "x" * 30  # test value only; the real one lives in .env
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
REFUND = dict(customer_id="C-1003", order_id="O-10034", line_no=1, amount=Decimal("64.00"))  # what verify checks
ISSUE = REFUND | {"qty": 1, "reason": "damaged"}  # what issue signs as well


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


def signer(clock=None, secret=SECRET):
    return TokenSigner(secret, clock=clock or Clock())


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def test_a_fresh_token_verifies():
    s = signer()
    token, claims = s.issue(**ISSUE)
    assert token.startswith("st1.")
    assert claims.expires_at == NOW + TOKEN_TTL
    assert s.verify(token, **REFUND) == claims


def test_every_token_has_its_own_id():
    # Step 7 uses token_id as the idempotency key: the same refund checked twice gives two tokens.
    s = signer()
    (t1, c1), (t2, c2) = s.issue(**ISSUE), s.issue(**ISSUE)
    assert t1 != t2 and c1.token_id != c2.token_id and len(c1.token_id) == 16
    assert s.verify(t1, **REFUND).token_id == c1.token_id
    assert s.verify(t1, **REFUND).qty == 1


def test_a_tampered_qty_breaks_the_signature():
    s = signer()
    token, _ = s.issue(**ISSUE)
    prefix, payload, sig = token.split(".")
    body = json.loads(unb64(payload))
    body["qty"] = 2
    forged = ".".join([prefix, b64(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()), sig])
    with pytest.raises(TokenError) as e:
        s.verify(forged, **REFUND)
    assert e.value.code is TokenErrorCode.BAD_SIGNATURE


@pytest.mark.parametrize("bad", [{"qty": 0}, {"line_no": 0}])
def test_issue_refuses_nonsense_claims(bad):
    with pytest.raises(ValueError):
        signer().issue(**(ISSUE | bad))


def test_the_amount_can_be_spelled_differently():
    s = signer()
    token, _ = s.issue(**ISSUE)
    assert s.verify(token, **(REFUND | {"amount": Decimal("64")})).amount == Decimal("64.00")


@pytest.mark.parametrize("field,value", [
    ("amount", Decimal("640.00")),
    ("amount", Decimal("64.01")),
    ("line_no", 2),
    ("order_id", "O-10047"),
    ("customer_id", "C-1001"),
])
def test_a_token_for_a_different_refund_is_a_mismatch(field, value):
    s = signer()
    token, _ = s.issue(**ISSUE)
    with pytest.raises(TokenError) as e:
        s.verify(token, **(REFUND | {field: value}))
    assert e.value.code is TokenErrorCode.MISMATCH


def test_a_tampered_amount_breaks_the_signature():
    # The attack: decode the readable claims, raise the amount, re-encode, keep the signature.
    s = signer()
    token, _ = s.issue(**ISSUE)
    prefix, payload, sig = token.split(".")
    body = json.loads(unb64(payload))
    body["amt"] = "640.00"
    forged = ".".join([prefix, b64(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()), sig])
    with pytest.raises(TokenError) as e:
        s.verify(forged, **(REFUND | {"amount": Decimal("640.00")}))
    assert e.value.code is TokenErrorCode.BAD_SIGNATURE


def test_a_tampered_expiry_breaks_the_signature():
    s = signer()
    token, _ = s.issue(**ISSUE)
    prefix, payload, sig = token.split(".")
    body = json.loads(unb64(payload))
    body["exp"] += 86400
    forged = ".".join([prefix, b64(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()), sig])
    with pytest.raises(TokenError) as e:
        s.verify(forged, **REFUND)
    assert e.value.code is TokenErrorCode.BAD_SIGNATURE


def test_a_token_signed_with_another_secret_fails():
    token, _ = signer(secret="another-secret-" + "y" * 30).issue(**ISSUE)
    with pytest.raises(TokenError) as e:
        signer().verify(token, **REFUND)
    assert e.value.code is TokenErrorCode.BAD_SIGNATURE


def test_a_token_expires():
    clock = Clock()
    s = signer(clock)
    token, _ = s.issue(**ISSUE)
    clock.now = NOW + TOKEN_TTL - timedelta(seconds=1)
    s.verify(token, **REFUND)  # still good one second before
    clock.now = NOW + TOKEN_TTL
    with pytest.raises(TokenError) as e:
        s.verify(token, **REFUND)
    assert e.value.code is TokenErrorCode.EXPIRED


@pytest.mark.parametrize("token", [
    "", "hello", "st1.abc", "st2.e30.AAAA", "st1.!!!.???", "st1.a.b.c", None, 12345,
    "st1." + b64(b"not json") + ".AAAA",
])
def test_garbage_is_malformed_or_unsigned(token):
    with pytest.raises(TokenError) as e:
        signer().verify(token, **REFUND)
    assert e.value.code in (TokenErrorCode.MALFORMED, TokenErrorCode.BAD_SIGNATURE)


def test_a_signed_but_invalid_payload_is_malformed():
    # Only reachable with the secret, but the parser must still refuse it cleanly.
    s = signer()
    payload = json.dumps({"cid": "bob"}).encode()
    token = f"st1.{b64(payload)}.{b64(s._sign(payload))}"
    with pytest.raises(TokenError) as e:
        s.verify(token, **REFUND)
    assert e.value.code is TokenErrorCode.MALFORMED


def test_the_default_clock_is_real_utc_time():
    now = TokenSigner(SECRET).now()
    assert now.utcoffset() == timedelta(0) and abs(now - datetime.now(UTC)) < timedelta(seconds=5)


def test_a_short_secret_is_refused():
    with pytest.raises(ValueError):
        TokenSigner("too-short")


def test_a_naive_clock_is_refused():
    with pytest.raises(ValueError):
        TokenSigner(SECRET, clock=lambda: datetime(2026, 12, 5)).issue(**ISSUE)


def test_from_env_fails_closed_without_a_secret(monkeypatch):
    monkeypatch.delenv(SECRET_ENV, raising=False)
    with pytest.raises(RuntimeError, match=SECRET_ENV):
        TokenSigner.from_env()
    monkeypatch.setenv(SECRET_ENV, SECRET)
    token, _ = TokenSigner.from_env(clock=Clock()).issue(**ISSUE)
    assert signer().verify(token, **REFUND)


def test_the_secret_is_not_in_the_token():
    token, _ = signer().issue(**ISSUE)
    assert SECRET not in token and b64(SECRET.encode()) not in token
