"""Refund confirmation tokens (Phase 1, Step 6; docs/SPEC.md section 5.2).

check_refund_eligibility *issues* a token; issue_refund (Step 7) *verifies* it.
The token is an HMAC-SHA256 signature over exactly what the rules approved:

    (customer_id, order_id, line_no, qty, amount, reason, expiry, token_id)

So the model's job is to carry a ticket, not to decide anything. It can't:
- make up an amount: changing "64.00" to "640.00" breaks the signature;
- reuse a token for another line, order or customer: they are signed too;
- skip the eligibility check: without the secret it can't make a valid token;
- hold on to a token forever: it expires (TOKEN_TTL);
- use one token twice: each has a random token_id, which issue_refund (Step 7) uses as the
  idempotency key, so a token can pay out once while a fresh token for another unit still can.

Format (all text, safe to pass through a model):  st1.<base64url(claims JSON)>.<base64url(signature)>
The claims are readable on purpose: they aren't secret, only unforgeable.

The secret comes from REFUND_TOKEN_SECRET in the git-ignored .env (load it with
. .\\scripts\\load-env.ps1). With no secret, nothing is signed and nothing verifies: fail closed.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from agent.core.models import CustomerId, OrderId, PositiveMoney, RefundReason

SECRET_ENV = "REFUND_TOKEN_SECRET"
MIN_SECRET_LENGTH = 32
TOKEN_TTL = timedelta(minutes=15)  # long enough for "shall I go ahead?", short enough to go stale
_PREFIX = "st1"  # ShopHelper token, version 1. A new format gets a new prefix.

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


class TokenErrorCode(StrEnum):
    MALFORMED = "malformed"
    BAD_SIGNATURE = "bad_signature"
    EXPIRED = "expired"
    MISMATCH = "mismatch"  # validly signed, but for a different order, line, amount or customer


class TokenError(Exception):
    def __init__(self, code: TokenErrorCode, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code


class TokenClaims(BaseModel):
    """What a token promises. `amount` is exactly `qty` units at the line's unit price, as the rules allowed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    customer_id: CustomerId
    order_id: OrderId
    line_no: int = Field(ge=1)
    qty: int = Field(ge=1)
    amount: PositiveMoney
    reason: RefundReason  # BR-3 depends on it, so the refund record must keep the checked reason
    expires_at: AwareDatetime
    token_id: str = Field(pattern=r"^[A-Za-z0-9_-]{16}$")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _canonical_amount(amount: Decimal) -> str:
    # One spelling per amount, so 64, 64.0 and 64.00 can't give different payloads.
    return f"{amount.quantize(Decimal('0.01'))}"


def _payload(claims: TokenClaims) -> bytes:
    body = {
        "cid": claims.customer_id,
        "oid": claims.order_id,
        "ln": claims.line_no,
        "qty": claims.qty,
        "amt": _canonical_amount(claims.amount),
        "rsn": claims.reason.value,
        "exp": int(claims.expires_at.timestamp()),
        "tid": claims.token_id,
    }
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


class TokenSigner:
    """Signs and verifies confirmation tokens. Our code builds it; the model never sees it.

    `clock` is the one source of "now" for a tool call: tests pass a fixed clock, so the
    rules (30-day window, daily cap) and the token expiry all see the same moment.
    """

    def __init__(self, secret: str | bytes, ttl: timedelta = TOKEN_TTL, clock: Clock = utc_now) -> None:
        key = secret.encode("utf-8") if isinstance(secret, str) else secret
        if len(key) < MIN_SECRET_LENGTH:
            raise ValueError(f"the token secret must be at least {MIN_SECRET_LENGTH} characters")
        self._key = key
        self.ttl = ttl
        self.clock = clock

    @classmethod
    def from_env(cls, clock: Clock = utc_now) -> TokenSigner:
        secret = os.environ.get(SECRET_ENV, "")
        if not secret:
            raise RuntimeError(
                f"{SECRET_ENV} is not set. Put a random value in .env (see .env.example), "
                r"then load it with: . .\scripts\load-env.ps1"
            )
        return cls(secret, clock=clock)

    def now(self) -> datetime:
        now = self.clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("the clock must return a timezone-aware datetime")
        return now

    def _sign(self, payload: bytes) -> bytes:
        return hmac.new(self._key, _PREFIX.encode() + b"." + payload, hashlib.sha256).digest()

    def issue(self, *, customer_id: str, order_id: str, line_no: int, qty: int, amount: Decimal,
              reason: RefundReason | str) -> tuple[str, TokenClaims]:
        # Drop microseconds: the token carries whole seconds, so expires_at matches it exactly.
        expires_at = (self.now() + self.ttl).astimezone(UTC).replace(microsecond=0)
        claims = TokenClaims(customer_id=customer_id, order_id=order_id, line_no=line_no, qty=qty,
                             amount=amount, reason=reason, expires_at=expires_at, token_id=secrets.token_urlsafe(12))
        payload = _payload(claims)
        return f"{_PREFIX}.{_b64(payload)}.{_b64(self._sign(payload))}", claims

    def verify(self, token: str, *, customer_id: str, order_id: str, line_no: int,
               amount: Decimal) -> TokenClaims:
        """Return the claims if `token` is genuine, unexpired and for exactly this refund. Else raise TokenError.

        The caller (issue_refund) passes the amount the model sent; it must equal the signed
        amount exactly. The claims carry qty and token_id for the refund record.

        The signature is checked first (in constant time), so nothing in an unsigned
        payload is ever trusted, not even enough to report what it says.
        """
        try:
            prefix, payload_b64, sig_b64 = str(token).split(".")
            if prefix != _PREFIX:
                raise ValueError("unknown token version")
            payload, signature = _unb64(payload_b64), _unb64(sig_b64)
        except (ValueError, binascii.Error) as e:
            raise TokenError(TokenErrorCode.MALFORMED, "not a confirmation token") from e

        if not hmac.compare_digest(signature, self._sign(payload)):
            raise TokenError(TokenErrorCode.BAD_SIGNATURE, "the token was not issued by us, or was changed")

        try:
            body = json.loads(payload, parse_float=Decimal)
            claims = TokenClaims(customer_id=body["cid"], order_id=body["oid"], line_no=body["ln"],
                                 qty=body["qty"], amount=Decimal(body["amt"]), reason=body["rsn"],
                                 expires_at=datetime.fromtimestamp(body["exp"], UTC),
                                 token_id=body["tid"])
        except (ValueError, KeyError, TypeError, ValidationError) as e:
            raise TokenError(TokenErrorCode.MALFORMED, "the token payload is not valid") from e

        if self.now() >= claims.expires_at:
            raise TokenError(TokenErrorCode.EXPIRED, "the token has expired; check eligibility again")

        expected = (customer_id, order_id, line_no, _canonical_amount(Decimal(amount)))
        actual = (claims.customer_id, claims.order_id, claims.line_no, _canonical_amount(claims.amount))
        if expected != actual:
            raise TokenError(TokenErrorCode.MISMATCH, "the token is for a different refund")
        return claims
