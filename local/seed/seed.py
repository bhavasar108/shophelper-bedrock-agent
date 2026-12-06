"""Create ShopHelper tables and load mock-data/ into a local DynamoDB endpoint.

Works against DynamoDB Local, the AWS Emulator, or LocalStack: set AWS_ENDPOINT_URL_DYNAMODB.
Refuses to run without an explicit endpoint, so it can never write to real AWS by accident.
"""
import json
import os
import sys
from decimal import Decimal
from pathlib import Path

import boto3

endpoint = os.environ.get("AWS_ENDPOINT_URL_DYNAMODB")
if not endpoint:
    sys.exit("AWS_ENDPOINT_URL_DYNAMODB is not set; refusing to seed real AWS.")

prefix = os.environ.get("TABLE_PREFIX", "shophelper-dev")
data = Path(os.environ.get("MOCK_DATA_DIR", "mock-data"))
ddb = boto3.resource("dynamodb", endpoint_url=endpoint)

S, N = "S", "N"
TABLES = {
    "customers": ([("customer_id", S)], [], None),
    "orders": ([("customer_id", S), ("order_id", S)], [("order_id-index", "order_id", None)], None),
    "products": ([("sku", S)], [], None),
    "refunds": ([("order_id", S), ("refund_id", S)], [("customer-date-index", "customer_id", "created_at")], None),
    "cases": ([("case_id", S)], [("status-created-index", "status", "created_at")], None),
    "audit-log": ([("day", S), ("ts_event", S)], [], None),
    "spend-ledger": ([("principal", S), ("day", S)], [], None),
}


def create(short, keys, gsis):
    name = f"{prefix}-{short}"
    existing = [t.name for t in ddb.tables.all()]
    if name in existing:
        ddb.Table(name).delete()
        ddb.Table(name).wait_until_not_exists()
    attrs = {k: t for k, t in keys}
    for _, h, r in gsis:
        attrs.setdefault(h, S)
        if r:
            attrs.setdefault(r, S)
    kwargs = dict(
        TableName=name,
        BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": keys[0][0], "KeyType": "HASH"}]
        + ([{"AttributeName": keys[1][0], "KeyType": "RANGE"}] if len(keys) > 1 else []),
        AttributeDefinitions=[{"AttributeName": k, "AttributeType": t} for k, t in attrs.items()],
    )
    if gsis:
        kwargs["GlobalSecondaryIndexes"] = [
            {"IndexName": n, "Projection": {"ProjectionType": "ALL"},
             "KeySchema": [{"AttributeName": h, "KeyType": "HASH"}] + ([{"AttributeName": r, "KeyType": "RANGE"}] if r else [])}
            for n, h, r in gsis
        ]
    t = ddb.create_table(**kwargs)
    t.wait_until_exists()
    return t


def load(path):
    return json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)


def clean(item):
    return {k: v for k, v in item.items() if v is not None and v != ""}


for short, (keys, gsis, _) in TABLES.items():
    create(short, keys, gsis)

for short, file in [("customers", "customers.json"), ("orders", "orders.json"),
                    ("products", "products.json"), ("refunds", "refund_history.json")]:
    table = ddb.Table(f"{prefix}-{short}")
    rows = load(data / file)
    with table.batch_writer() as bw:
        for r in rows:
            bw.put_item(Item=clean(r))
    print(f"{table.name}: {len(rows)} items")
print("seed complete")
