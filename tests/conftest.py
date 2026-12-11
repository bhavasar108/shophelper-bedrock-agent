"""Shared test setup."""

import os
import socket
import threading
import uuid
from urllib.parse import urlparse

import pytest

from agent.core.data_loader import load_all


@pytest.fixture(autouse=True)
def _cli_state_in_tmp(tmp_path, monkeypatch):
    # The CLI saves its writes between commands (Step 7). Tests must never touch the real file.
    monkeypatch.setenv("SHOPHELPER_CLI_STATE", str(tmp_path / "cli-state.json"))
    # Step 9: tests choose their repo themselves. A REPO=dynamodb left in the shell is ignored.
    monkeypatch.delenv("REPO", raising=False)


# ---- DynamoDB (Step 9) ----------------------------------------------------------------

@pytest.fixture(scope="session")
def mock_data():
    """The validated mock data, loaded once. The models are frozen, so sharing is safe."""
    return load_all()


@pytest.fixture
def _fake_aws_env(monkeypatch):
    """Dummy credentials, and no profile: a test can never reach a real AWS account,
    even when the shell has .env loaded (AWS_PROFILE=shophelper-dev)."""
    for name in ("AWS_PROFILE", "AWS_SESSION_TOKEN", "AWS_ENDPOINT_URL_DYNAMODB", "AWS_ENDPOINT_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


@pytest.fixture(scope="session")
def _moto_client():
    """moto's fake DynamoDB, started once. Each test gets its own tables (a fresh prefix)."""
    import boto3
    from moto import mock_aws

    with pytest.MonkeyPatch.context() as mp:
        for name in ("AWS_PROFILE", "AWS_SESSION_TOKEN", "AWS_ENDPOINT_URL_DYNAMODB", "AWS_ENDPOINT_URL"):
            mp.delenv(name, raising=False)
        mp.setenv("AWS_ACCESS_KEY_ID", "testing")
        mp.setenv("AWS_SECRET_ACCESS_KEY", "testing")
        with mock_aws():
            yield boto3.client("dynamodb", region_name="us-east-1")


@pytest.fixture
def moto_repo(_fake_aws_env, _moto_client, mock_data):
    """A DynamoRepo on moto's in-process fake DynamoDB, seeded from mock-data/. Fresh per test."""
    from agent.core.repo_dynamodb import TABLES, DynamoRepo, create_tables, load_mock_data, table_name

    prefix = f"shophelper-test-{uuid.uuid4().hex[:8]}"
    create_tables(_moto_client, prefix)
    load_mock_data(_moto_client, mock_data, prefix)
    yield DynamoRepo(_OneRequestAtATime(_moto_client), prefix)
    for short in TABLES:
        _moto_client.delete_table(TableName=table_name(prefix, short))


class _OneRequestAtATime:
    """moto's fake isn't thread-safe (its dicts change under a reader), while real DynamoDB
    handles every request atomically. A lock per request gives moto that same guarantee, so
    a race between threads is decided by the condition expressions, which is what the tests
    check. DynamoDB Local runs the same race with real parallel requests."""

    def __init__(self, client) -> None:
        self._client = client
        self._lock = threading.Lock()

    def __getattr__(self, name):
        method = getattr(self._client, name)

        def locked(*args, **kwargs):
            with self._lock:
                return method(*args, **kwargs)

        return locked


def dynamodb_local_url() -> str:
    return os.environ.get("SHOPHELPER_TEST_DYNAMODB_URL", "http://localhost:8000")


def _reachable(url: str) -> bool:
    u = urlparse(url)
    try:
        with socket.create_connection((u.hostname, u.port or 80), timeout=0.5):
            return True
    except OSError:
        return False


@pytest.fixture(scope="session")
def _dynamodb_local_up() -> bool:
    # Checked once: on Windows a refused connection takes about a second.
    return _reachable(dynamodb_local_url())


@pytest.fixture
def dynamodb_local_repo(mock_data, _dynamodb_local_up):
    """A DynamoRepo on DynamoDB Local (docker compose ... up -d dynamodb-local)."""
    url = dynamodb_local_url()
    if not _dynamodb_local_up:
        pytest.skip(f"DynamoDB Local is not running at {url} "
                    "(docker compose --env-file local/.env -f local/docker-compose.yml up -d dynamodb-local)")
    from agent.core.repo_dynamodb import local_client

    yield from _repo_in_fresh_tables(local_client(url), mock_data)


# ---- AWS Emulator (Step 10) -------------------------------------------------------------

def emulator_url() -> str:
    return os.environ.get("SHOPHELPER_TEST_EMULATOR_URL", "https://127.0.0.1:9297")


@pytest.fixture(scope="session")
def _emulator_up() -> bool:
    return _reachable(emulator_url())


@pytest.fixture
def emulator_repo(mock_data, _emulator_up):
    """A DynamoRepo on the AWS Emulator (docker compose ... --profile emulator up -d aws-emulator),
    signed with the keys that run of the emulator wrote, over HTTPS with its CA."""
    url = emulator_url()
    if not _emulator_up:
        pytest.skip(f"the AWS Emulator is not running at {url} "
                    "(docker compose --env-file local/.env -f local/docker-compose.yml --profile emulator up -d aws-emulator)")
    from agent.core.repo_dynamodb import emulator_client

    yield from _repo_in_fresh_tables(emulator_client(url), mock_data)


def _repo_in_fresh_tables(client, mock_data):
    """Seed tables with a random prefix, so tests never touch the shophelper-dev tables the CLI
    uses, and delete them afterwards."""
    from agent.core.repo_dynamodb import TABLES, DynamoRepo, create_tables, load_mock_data, table_name

    prefix = f"shophelper-test-{uuid.uuid4().hex[:8]}"
    create_tables(client, prefix)
    try:
        load_mock_data(client, mock_data, prefix)
        yield DynamoRepo(client, prefix)
    finally:
        for short in TABLES:
            client.delete_table(TableName=table_name(prefix, short))
