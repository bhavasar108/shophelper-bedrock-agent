"""Shared test setup."""

import pytest


@pytest.fixture(autouse=True)
def _cli_state_in_tmp(tmp_path, monkeypatch):
    # The CLI saves its writes between commands (Step 7). Tests must never touch the real file.
    monkeypatch.setenv("SHOPHELPER_CLI_STATE", str(tmp_path / "cli-state.json"))
