"""Create the ShopHelper tables and load mock-data/ into a local DynamoDB endpoint (Phase 1, Step 9).

Works against DynamoDB Local, the AWS Emulator or LocalStack: set AWS_ENDPOINT_URL_DYNAMODB.
It refuses to run without an explicit endpoint, so it can never write to real AWS by accident.

The table layout and the item format come from agent/core/repo_dynamodb.py, the same code
DynamoRepo and the tests use, so what is seeded is exactly what the repo expects to read.

    docker compose --env-file local/.env -f local/docker-compose.yml up -d dynamodb-local seed
    # or from the host, with the venv active:
    $env:AWS_ENDPOINT_URL_DYNAMODB="http://localhost:8000"; python local/seed/seed.py
"""

import os
import sys
from pathlib import Path

endpoint = os.environ.get("AWS_ENDPOINT_URL_DYNAMODB")
if not endpoint:
    sys.exit("AWS_ENDPOINT_URL_DYNAMODB is not set; refusing to seed real AWS.")

# The repo root (the container mounts agent/ and mock-data/ the same way under /work).
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from agent.core.data_loader import load_all  # noqa: E402
from agent.core.repo_dynamodb import DEFAULT_PREFIX, DynamoRepo, create_tables, load_mock_data  # noqa: E402

repo = DynamoRepo.from_env()  # dummy credentials: a local endpoint accepts any
prefix = os.environ.get("TABLE_PREFIX", DEFAULT_PREFIX)
create_tables(repo._c, prefix)
counts = load_mock_data(repo._c, load_all(), prefix)
for name, n in counts.items():
    print(f"{prefix} {name}: {n} items")
print(f"seed complete ({endpoint})")
