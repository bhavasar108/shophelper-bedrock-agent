"""DynamoRepo: the Step 4 `Repo` interface on DynamoDB (Phase 1, Step 9).

The tools don't change at all. They still talk to `Repo`, and this class answers the same
calls with DynamoDB requests. It runs against:

    moto            in-process fake, for unit tests (no Docker)
    DynamoDB Local  a real local server: docker compose ... up -d dynamodb-local seed
    AWS Emulator    Step 10: the same code, over HTTPS with the keys the emulator writes (see
                    emulator_client); local/README.md lists what it does and doesn't cover
    real DynamoDB   Phase 2

Tables (docs/SPEC.md section 8), each named "<prefix>-<name>", for example shophelper-dev-orders:

    customers   PK customer_id
    orders      PK customer_id, SK order_id      GSI order_id-index
    products    PK sku
    refunds     PK order_id,    SK refund_id     GSI customer-date-index (customer_id, created_at)
    cases       PK case_id                       GSI status-created-index, customer-created-index
    audit-log   PK day,         SK ts_event      ("2026-12-05", "<ts>#<event_id>")
    spend-ledger PK principal,  SK day           (Step 20 / Phase 2; created, not used yet)

The interesting part is add_refund. In memory, one lock made "check, then write" atomic.
DynamoDB has no lock you can hold, so the same guarantees come from ONE TransactWriteItems
call whose items all succeed or all fail. The refunds table holds three kinds of helper item
next to the refunds (single-table style: the sort key says what an item is):

    order_id = O-10034            refund_id = RF-1A2B...   a refund
    order_id = O-10034            refund_id = LINE#1       how much line 1 has refunded (BR-5)
    order_id = IDEM#<key>         refund_id = LOCK         this idempotency key is used
    order_id = AGENT-DAY#<date>   refund_id = TOTAL        what the agent issued that day (BR-7)

    TransactWriteItems
      1. Put the refund        if attribute_not_exists  -> else ConflictError (same refund_id)
      2. Put IDEM#<key>        if attribute_not_exists  -> else ConflictError (one token pays once)
      3. Update LINE#n  refunded += amount   if refunded <= line_total - amount -> else OverRefundError
      4. Update AGENT-DAY total += amount    if total <= cap - amount           -> else DailyCapError

Helper items have no customer_id, so they never show up in customer-date-index: a sparse
index. Seeding computes LINE# and AGENT-DAY# from the mock refunds, so the counters start right.
"""

from __future__ import annotations

import os
import random
import time
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import boto3
import botocore.session
from botocore.credentials import SharedCredentialProvider
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError
from pydantic import BaseModel

from agent.core.data_loader import MockData, load_all
from agent.core.models import AuditEvent, Case, CaseStatus, Order, Product, Refund, RefundStatus
from agent.core.repo import _LIVE, ConflictError, DailyCapError, OverRefundError, RepoError

DEFAULT_PREFIX = "shophelper-dev"

# Table layout: short name -> (key attributes, GSIs as (index name, hash key, range key or None)).
# All keys are strings. local/seed/seed.py and the tests create tables from this one definition.
TABLES: dict[str, tuple[list[str], list[tuple[str, str, str | None]]]] = {
    "customers": (["customer_id"], []),
    "orders": (["customer_id", "order_id"], [("order_id-index", "order_id", None)]),
    "products": (["sku"], []),
    "refunds": (["order_id", "refund_id"], [("customer-date-index", "customer_id", "created_at")]),
    "cases": (["case_id"], [("status-created-index", "status", "created_at"),
                            ("customer-created-index", "customer_id", "created_at")]),
    "audit-log": (["day", "ts_event"], []),
    "spend-ledger": (["principal", "day"], []),
}

# DynamoDB has one Number type and forgets "64.00" vs "64". These fields are money: they come
# back as 2-decimal Decimals, so a tool prints "64.00" whichever repo it runs on.
_MONEY = frozenset({"amount", "unit_price", "subtotal", "shipping", "total", "price", "refunded", "issued"})
_CENT = Decimal("0.01")
_ZERO = Decimal("0.00")

_ser, _deser = TypeSerializer(), TypeDeserializer()

# The helper items in the refunds table (see the module docstring).
_LINE, _IDEM, _DAY = "LINE#", "IDEM#", "AGENT-DAY#"


# ---- items <-> models -----------------------------------------------------------------

def _to_attr(value: Any) -> Any:
    """Python value -> something TypeSerializer accepts (no floats, no datetimes, no None)."""
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _to_attr(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_to_attr(v) for v in value]
    return value


def _from_attr(key: str | None, value: Any) -> Any:
    if isinstance(value, Decimal):
        if key in _MONEY:
            return value.quantize(_CENT)
        return int(value) if value == value.to_integral_value() else value
    if isinstance(value, dict):
        return {k: _from_attr(k, v) for k, v in value.items()}
    if isinstance(value, list):
        return [_from_attr(None, v) for v in value]
    return value


def to_item(model: BaseModel, **extra: Any) -> dict[str, Any]:
    """A model as a low-level DynamoDB item ({"amount": {"N": "64.00"}, ...})."""
    plain = _to_attr({**model.model_dump(), **extra})
    return {k: _ser.serialize(v) for k, v in plain.items()}


def from_item[M: BaseModel](cls: type[M], item: dict[str, Any], drop: tuple[str, ...] = ()) -> M:
    """A low-level item back into a validated model. `drop` removes storage-only keys."""
    plain = {k: _from_attr(k, _deser.deserialize(v)) for k, v in item.items() if k not in drop}
    return cls.model_validate(plain)


def _key(**parts: str) -> dict[str, Any]:
    return {k: {"S": v} for k, v in parts.items()}


def _n(value: Decimal) -> dict[str, str]:
    return {"N": str(value)}


# ---- creating and seeding tables ------------------------------------------------------

def table_name(prefix: str, short: str) -> str:
    return f"{prefix}-{short}"


# boto's table waiters poll every 20 s. DynamoDB Local never needs a second poll, but the AWS
# Emulator, like real DynamoDB, keeps a deleted table in DELETING for about 2 s (Step 10): at
# 20 s a table, re-seeding seven tables took over two minutes.
_POLL = {"Delay": 1, "MaxAttempts": 120}


def create_tables(client, prefix: str = DEFAULT_PREFIX) -> None:
    """(Re)create every table, empty. Existing tables with these names are deleted first."""
    existing = set()
    for page in client.get_paginator("list_tables").paginate():
        existing.update(page["TableNames"])
    for short, (keys, gsis) in TABLES.items():
        name = table_name(prefix, short)
        if name in existing:
            client.delete_table(TableName=name)
            client.get_waiter("table_not_exists").wait(TableName=name, WaiterConfig=_POLL)
        attrs = dict.fromkeys(keys)
        for _, h, r in gsis:
            attrs[h] = None
            if r:
                attrs[r] = None
        kwargs: dict[str, Any] = {
            "TableName": name,
            "BillingMode": "PAY_PER_REQUEST",
            "KeySchema": [{"AttributeName": keys[0], "KeyType": "HASH"}]
            + ([{"AttributeName": keys[1], "KeyType": "RANGE"}] if len(keys) > 1 else []),
            "AttributeDefinitions": [{"AttributeName": a, "AttributeType": "S"} for a in attrs],
        }
        if gsis:
            kwargs["GlobalSecondaryIndexes"] = [
                {"IndexName": n, "Projection": {"ProjectionType": "ALL"},
                 "KeySchema": [{"AttributeName": h, "KeyType": "HASH"}]
                 + ([{"AttributeName": r, "KeyType": "RANGE"}] if r else [])}
                for n, h, r in gsis
            ]
        client.create_table(**kwargs)
    for short in TABLES:
        client.get_waiter("table_exists").wait(TableName=table_name(prefix, short), WaiterConfig=_POLL)


def _batch_put(client, table: str, items: list[dict[str, Any]]) -> None:
    for i in range(0, len(items), 25):  # BatchWriteItem takes at most 25 items
        pending = {table: [{"PutRequest": {"Item": it}} for it in items[i:i + 25]]}
        while pending:
            pending = client.batch_write_item(RequestItems=pending).get("UnprocessedItems") or {}


def load_mock_data(client, data: MockData, prefix: str = DEFAULT_PREFIX) -> dict[str, int]:
    """Write the mock data, plus the BR-5 and BR-7 counters the refunds imply. Returns item counts."""
    t = lambda short: table_name(prefix, short)  # noqa: E731
    _batch_put(client, t("customers"), [to_item(c) for c in data.customers.values()])
    _batch_put(client, t("orders"), [to_item(o) for o in data.orders.values()])
    _batch_put(client, t("products"), [to_item(p) for p in data.products.values()])

    lines: dict[tuple[str, int], Decimal] = defaultdict(lambda: _ZERO)
    days: dict[date, Decimal] = defaultdict(lambda: _ZERO)
    helpers = []
    for r in data.refunds:
        if r.status in _LIVE:
            lines[(r.order_id, r.line_no)] += r.amount
            helpers.append({**_key(order_id=_IDEM + r.idempotency_key, refund_id="LOCK"),
                            "ref_order_id": {"S": r.order_id}, "ref_refund_id": {"S": r.refund_id}})
        if r.actor == "agent" and r.status is RefundStatus.ISSUED:
            days[r.created_at] += r.amount
    helpers += [{**_key(order_id=o, refund_id=f"{_LINE}{n}"), "refunded": _n(v)} for (o, n), v in lines.items()]
    helpers += [{**_key(order_id=f"{_DAY}{d.isoformat()}", refund_id="TOTAL"), "issued": _n(v)}
                for d, v in days.items()]
    _batch_put(client, t("refunds"), [to_item(r) for r in data.refunds] + helpers)
    return {"customers": len(data.customers), "orders": len(data.orders), "products": len(data.products),
            "refunds": len(data.refunds), "counters": len(helpers)}


# ---- the repo -------------------------------------------------------------------------

def local_client(endpoint: str, region: str = "us-east-1"):
    """A DynamoDB client for a local endpoint, signed with the dummy credentials local/local.
    DynamoDB Local accepts any; real AWS would reject them. Set on a botocore session, so no
    AWS profile or key from the shell (.env) is ever picked up."""
    session = botocore.session.Session()
    session.set_credentials("local", "local")
    return boto3.Session(botocore_session=session).client("dynamodb", endpoint_url=endpoint, region_name=region)


def emulator_home() -> Path:
    """Where the AWS Emulator writes each run's files: <home>/<port>/emulator_credentials, ca.pem."""
    return Path(os.environ.get("AWS_EMULATOR_HOME") or Path.home() / ".aws" / "emulator")


def emulator_client(endpoint: str, region: str = "us-east-1"):
    """A DynamoDB client for the AWS Emulator (Step 10).

    Unlike DynamoDB Local, the emulator checks SigV4 signatures and speaks HTTPS with its own CA.
    Every start makes new keys and a new CA, written to <emulator_home>/<port>/. So the keys
    and CA are read from there, for the port in the endpoint, rather than taken from the shell:
    as with local_client, no real AWS profile or key can ever be picked up.
    """
    port = urlparse(endpoint).port
    run = emulator_home() / str(port)
    # botocore's own reader for a credentials file, pointed at this one file only.
    keys = SharedCredentialProvider(creds_filename=str(run / "emulator_credentials"), profile_name="default").load()
    if keys is None:
        raise RuntimeError(f"no AWS Emulator keys in {run}: is the emulator running on port {port}?")
    session = botocore.session.Session()
    session.set_credentials(keys.access_key, keys.secret_key)
    return boto3.Session(botocore_session=session).client(
        "dynamodb", endpoint_url=endpoint, region_name=region, verify=str(run / "ca.pem"))


def _reasons(error: ClientError) -> list[str]:
    """Why a TransactWriteItems was cancelled: one code per item, in order ("None" = that item was fine)."""
    reasons = error.response.get("CancellationReasons")
    if reasons:
        return [r.get("Code", "None") for r in reasons]
    # Some emulators only put the reasons in the message: "... reasons [ConditionalCheckFailed, None]"
    message = error.response.get("Error", {}).get("Message", "")
    inside = message[message.rfind("[") + 1:message.rfind("]")] if "[" in message else ""
    return [part.strip() for part in inside.split(",") if part.strip()]


class DynamoRepo:
    """A Repo backed by DynamoDB. Uses the low-level client (thread-safe, unlike boto3 resources)."""

    TRANSACTION_RETRIES = 8

    def __init__(self, client, prefix: str = DEFAULT_PREFIX) -> None:
        self._c = client
        self._prefix = prefix

    @classmethod
    def from_env(cls) -> DynamoRepo:
        """Connect to the endpoint in AWS_ENDPOINT_URL_DYNAMODB (DynamoDB Local or the AWS Emulator).

        Phase 1 is local only, so no endpoint is an error rather than a quiet fall-through to
        real AWS. The credentials are never the shell's for the same reason: dummies for DynamoDB
        Local, which accepts any, or the AWS Emulator's own keys. Real AWS rejects both.
        """
        endpoint = os.environ.get("AWS_ENDPOINT_URL_DYNAMODB")
        if not endpoint:
            raise RuntimeError("REPO=dynamodb needs AWS_ENDPOINT_URL_DYNAMODB, for example "
                               "http://localhost:8000 (DynamoDB Local). Phase 1 never uses real AWS.")
        region = os.environ.get("AWS_REGION", "us-east-1")
        # https:// is the AWS Emulator (its own keys and CA); http:// is DynamoDB Local (any keys).
        make = emulator_client if endpoint.startswith("https://") else local_client
        return cls(make(endpoint, region), os.environ.get("TABLE_PREFIX", DEFAULT_PREFIX))

    def _t(self, short: str) -> str:
        return table_name(self._prefix, short)

    def _get(self, short: str, **key: str) -> dict[str, Any] | None:
        return self._c.get_item(TableName=self._t(short), Key=_key(**key), ConsistentRead=True).get("Item")

    def _pages(self, call, short: str, **kwargs: Any) -> list[dict[str, Any]]:
        """All items of a Query or Scan. One response holds at most 1 MB, and LastEvaluatedKey
        says where the next page starts."""
        items: list[dict[str, Any]] = []
        while True:
            page = call(TableName=self._t(short), **kwargs)
            items.extend(page["Items"])
            if "LastEvaluatedKey" not in page:
                return items
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def _query(self, short: str, **kwargs: Any) -> list[dict[str, Any]]:
        return self._pages(self._c.query, short, **kwargs)

    def _scan(self, short: str, **kwargs: Any) -> list[dict[str, Any]]:
        return self._pages(self._c.scan, short, **kwargs)

    # ---- reads ----------------------------------------------------------------------

    def get_order(self, customer_id: str, order_id: str) -> Order | None:
        # GetItem on the full key: another customer's order_id simply isn't found (BR-6).
        item = self._get("orders", customer_id=customer_id, order_id=order_id)
        return from_item(Order, item) if item else None

    def list_orders(self, customer_id: str) -> list[Order]:
        items = self._query("orders", KeyConditionExpression="customer_id = :c",
                            ExpressionAttributeValues={":c": {"S": customer_id}})
        return sorted((from_item(Order, i) for i in items), key=lambda o: o.placed_at, reverse=True)

    def get_product(self, sku: str) -> Product | None:
        item = self._get("products", sku=sku)
        return from_item(Product, item) if item else None

    def _customer_exists(self, customer_id: str) -> bool:
        return self._get("customers", customer_id=customer_id) is not None

    def list_refunds(self, order_id: str) -> list[Refund]:
        # begins_with skips the LINE# counters that share the partition.
        items = self._query("refunds", ConsistentRead=True,
                            KeyConditionExpression="order_id = :o AND begins_with(refund_id, :rf)",
                            ExpressionAttributeValues={":o": {"S": order_id}, ":rf": {"S": "RF-"}})
        return self._oldest_first(items)

    def list_customer_refunds(self, customer_id: str) -> list[Refund]:
        # A GSI read is eventually consistent: a refund written a moment ago may be missing.
        # DynamoDB Local and moto are immediate; real DynamoDB usually is within a second.
        items = self._query("refunds", IndexName="customer-date-index",
                            KeyConditionExpression="customer_id = :c",
                            ExpressionAttributeValues={":c": {"S": customer_id}})
        return self._oldest_first(items)

    @staticmethod
    def _oldest_first(items: list[dict[str, Any]]) -> list[Refund]:
        return sorted((from_item(Refund, i) for i in items), key=lambda r: (r.created_at, r.refund_id))

    def refunds_today_total(self, day: date) -> Decimal:
        item = self._get("refunds", order_id=f"{_DAY}{day.isoformat()}", refund_id="TOTAL")
        return from_item_value(item, "issued")

    def get_case(self, case_id: str) -> Case | None:
        item = self._get("cases", case_id=case_id)
        return from_item(Case, item) if item else None

    def list_cases(self, customer_id: str) -> list[Case]:
        items = self._query("cases", IndexName="customer-created-index",
                            KeyConditionExpression="customer_id = :c",
                            ExpressionAttributeValues={":c": {"S": customer_id}})
        return sorted((from_item(Case, i) for i in items), key=lambda c: (c.created_at, c.case_id))

    def list_audit(self) -> list[AuditEvent]:
        # A Scan reads the whole table. Fine for tests and the CLI; the admin API in Phase 2
        # queries one day (the partition key) instead.
        items = self._scan("audit-log")
        events = [from_item(AuditEvent, i, drop=("day", "ts_event")) for i in items]
        return sorted(events, key=lambda e: (e.ts, e.event_id))

    # ---- writes ---------------------------------------------------------------------

    def add_refund(self, refund: Refund, agent_daily_cap: Decimal | None = None) -> Refund:
        order = self.get_order(refund.customer_id, refund.order_id)
        if order is None:
            raise RepoError(f"refund {refund.refund_id}: no order {refund.order_id} for {refund.customer_id}")
        line = order.line(refund.line_no)
        if line is None:
            raise RepoError(f"refund {refund.refund_id}: order {refund.order_id} has no line {refund.line_no}")

        live = refund.status in _LIVE
        counts_for_cap = refund.actor == "agent" and refund.status is RefundStatus.ISSUED
        table = self._t("refunds")
        # (what the item is, the transaction item): the first lets an error say which check failed.
        ops: list[tuple[str, dict[str, Any]]] = [("refund", {"Put": {
            "TableName": table, "Item": to_item(refund),
            "ConditionExpression": "attribute_not_exists(refund_id)"}})]
        if live:
            ops.append(("idempotency", {"Put": {
                "TableName": table,
                "Item": {**_key(order_id=_IDEM + refund.idempotency_key, refund_id="LOCK"),
                         "ref_order_id": {"S": refund.order_id}, "ref_refund_id": {"S": refund.refund_id}},
                "ConditionExpression": "attribute_not_exists(refund_id)"}}))
            ops.append(("line", {"Update": {
                "TableName": table, "Key": _key(order_id=refund.order_id, refund_id=f"{_LINE}{refund.line_no}"),
                "UpdateExpression": "SET refunded = if_not_exists(refunded, :zero) + :amt",
                # ":room" is what may already be refunded before this one. A first refund on the line
                # has no counter yet, so it only needs room >= 0 (the amount fits in the line).
                "ConditionExpression": "(attribute_not_exists(refunded) AND :room >= :zero) OR refunded <= :room",
                "ExpressionAttributeValues": {":zero": _n(_ZERO), ":amt": _n(refund.amount),
                                              ":room": _n(line.line_total - refund.amount)}}}))
        if counts_for_cap:
            update: dict[str, Any] = {
                "TableName": table,
                "Key": _key(order_id=f"{_DAY}{refund.created_at.isoformat()}", refund_id="TOTAL"),
                "UpdateExpression": "SET issued = if_not_exists(issued, :zero) + :amt",
                "ExpressionAttributeValues": {":zero": _n(_ZERO), ":amt": _n(refund.amount)}}
            if agent_daily_cap is not None:
                update["ConditionExpression"] = "(attribute_not_exists(issued) AND :room >= :zero) OR issued <= :room"
                update["ExpressionAttributeValues"][":room"] = _n(agent_daily_cap - refund.amount)
            ops.append(("cap", {"Update": update}))

        self._transact([op for _, op in ops], lambda failed: self._refund_error(
            refund, line.line_total, agent_daily_cap, [what for (what, _), code in zip(ops, failed)
                                                       if code == "ConditionalCheckFailed"]))
        return refund

    def _transact(self, items: list[dict[str, Any]], on_condition_failed) -> None:
        """Run one TransactWriteItems. Retry when DynamoDB cancels it only because another
        transaction touched the same items at the same moment (TransactionConflict): that's
        not a "no", just "try again". A failed condition is a real "no": on_condition_failed."""
        for attempt in range(self.TRANSACTION_RETRIES):
            try:
                self._c.transact_write_items(TransactItems=items)
                return
            except ClientError as e:
                code = e.response.get("Error", {}).get("Code")
                if code != "TransactionCanceledException":
                    if code == "TransactionConflictException":
                        time.sleep(random.uniform(0, 0.02 * 2 ** attempt))
                        continue
                    raise
                reasons = _reasons(e)
                if "ConditionalCheckFailed" in reasons:
                    raise on_condition_failed(reasons) from None
                if "TransactionConflict" not in reasons:
                    raise RepoError(f"transaction cancelled: {reasons}") from e
                time.sleep(random.uniform(0, 0.02 * 2 ** attempt))  # back off, then try again
        raise RepoError("too many conflicting writes at once: try again")

    def _refund_error(self, refund: Refund, line_total: Decimal, cap: Decimal | None,
                      failed: list[str]) -> RepoError:
        if "refund" in failed:
            item = self._get("refunds", order_id=refund.order_id, refund_id=refund.refund_id)
            return ConflictError(f"refund {refund.refund_id} already exists",
                                 existing=from_item(Refund, item) if item else None)
        if "idempotency" in failed:
            lock = self._get("refunds", order_id=_IDEM + refund.idempotency_key, refund_id="LOCK") or {}
            existing = None
            if lock:
                item = self._get("refunds", order_id=lock["ref_order_id"]["S"],
                                 refund_id=lock["ref_refund_id"]["S"])
                existing = from_item(Refund, item) if item else None
            status = f" ({existing.status})" if existing else ""
            ref = existing.refund_id if existing else "a refund"
            return ConflictError(f"{refund.idempotency_key} already has refund {ref}{status}", existing=existing)
        if "line" in failed:
            used = from_item_value(self._get("refunds", order_id=refund.order_id,
                                             refund_id=f"{_LINE}{refund.line_no}"), "refunded")
            return OverRefundError(f"{refund.order_id} line {refund.line_no}: {used} already refunded of "
                                   f"{line_total}, so {refund.amount} more is too much")
        today = self.refunds_today_total(refund.created_at)
        return DailyCapError(f"agent refunds on {refund.created_at}: {today} + {refund.amount} "
                             f"is over the {cap} cap")

    def add_case(self, case: Case) -> Case:
        if not self._customer_exists(case.customer_id):
            raise RepoError(f"case {case.case_id}: unknown customer {case.customer_id}")
        if case.order_id is not None and self.get_order(case.customer_id, case.order_id) is None:
            raise RepoError(f"case {case.case_id}: no order {case.order_id} for {case.customer_id}")
        try:
            self._c.put_item(TableName=self._t("cases"), Item=to_item(case),
                             ConditionExpression="attribute_not_exists(case_id)")
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise ConflictError(f"case {case.case_id} already exists") from None
            raise
        return case

    def decide_case(self, case_id: str, *, status: CaseStatus, by: str, at: datetime,
                    reason: str | None = None, refund_id: str | None = None) -> Case:
        if status is CaseStatus.OPEN:
            raise ValueError("a decision is approved or denied, not open")
        case = self.get_case(case_id)
        if case is None:
            raise RepoError(f"no case {case_id}")
        if case.status is not CaseStatus.OPEN:
            raise ConflictError(f"case {case_id} was already {case.status}")
        decided = Case.model_validate({**case.model_dump(), "status": status, "decided_by": by,
                                       "decided_at": at, "decision_reason": reason, "refund_id": refund_id})
        try:
            # Write the whole case back, but only if it is still open: if two supervisors
            # decide at once, the second write fails here instead of overwriting the first.
            self._c.put_item(TableName=self._t("cases"), Item=to_item(decided),
                             ConditionExpression="#s = :open",
                             ExpressionAttributeNames={"#s": "status"},
                             ExpressionAttributeValues={":open": {"S": CaseStatus.OPEN.value}})
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise ConflictError(f"case {case_id} was decided by someone else just now") from None
            raise
        return decided

    def add_audit(self, event: AuditEvent) -> AuditEvent:
        ts = event.ts.astimezone(timezone.utc)
        self._c.put_item(TableName=self._t("audit-log"),
                         Item=to_item(event, day=ts.date().isoformat(), ts_event=f"{ts.isoformat()}#{event.event_id}"))
        return event

    # ---- the CLI's `state show` --------------------------------------------------------

    def export_writes(self) -> dict[str, Any]:
        """Everything written since seeding, in the same shape as InMemoryRepo.export_writes().
        Seeded refunds are the ones whose idempotency key starts with "seed-"."""
        refunds = self._oldest_first(self._scan(
            "refunds", FilterExpression="begins_with(refund_id, :rf) AND NOT begins_with(idempotency_key, :seed)",
            ExpressionAttributeValues={":rf": {"S": "RF-"}, ":seed": {"S": "seed-"}}))
        cases = sorted((from_item(Case, i) for i in self._scan("cases")), key=lambda c: (c.created_at, c.case_id))
        return {
            "refunds": [r.model_dump(mode="json") for r in refunds],
            "cases": [c.model_dump(mode="json") for c in cases],
            "audit": [e.model_dump(mode="json") for e in self.list_audit()],
        }

    def reset(self) -> dict[str, int]:
        """Recreate the tables and load mock-data/ again (the CLI's `state reset`)."""
        create_tables(self._c, self._prefix)
        return load_mock_data(self._c, load_all(), self._prefix)


def from_item_value(item: dict[str, Any] | None, attr: str) -> Decimal:
    """A money counter from a helper item, 0.00 if the item doesn't exist yet."""
    if not item or attr not in item:
        return _ZERO
    return Decimal(item[attr]["N"]).quantize(_CENT)
