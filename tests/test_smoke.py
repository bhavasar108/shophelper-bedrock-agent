"""Step 1 smoke tests: the package installs, imports, and has the planned layout."""

import importlib
import sys

import agent


def test_python_version():
    assert sys.version_info >= (3, 12)


def test_package_imports_and_has_version():
    assert agent.__version__ == "0.1.0"


def test_planned_layout_exists():
    # The layers Phase 1 fills in, from docs/SPEC.md section 7.1.
    for name in (
        "agent.core",
        "agent.core.tools",
        "agent.core.policy",
        "agent.core.guardrails",
        "agent.adapters",
        "agent.adapters.local",
    ):
        importlib.import_module(name)
