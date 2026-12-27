"""Runs last: what the other tests left on the stand. Only useful after the whole suite."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from bridge_client import Bridge

pytestmark = pytest.mark.osticket_docker


def test_osticket_code_is_unmodified(bridge: Bridge) -> None:
    assert bridge.stand.core_differences() == []


def test_the_bridge_caused_no_php_error(bridge: Bridge) -> None:
    lines = bridge.stand.logs("osticket").splitlines()
    fatal = ("PHP Fatal", "PHP Parse error", "Uncaught ", "Segmentation fault")
    assert [line for line in lines if any(word in line for word in fatal)] == []
    assert [line for line in lines if "PHP " in line and "plugins/ai-bridge/" in line] == []


def test_every_failure_was_an_expected_one(bridge: Bridge) -> None:
    lines = bridge.stand.logs("osticket").splitlines()
    assert [line for line in lines if " ai-bridge " in line and " 500 " in line] == []


def test_every_endpoint_of_the_contract_has_worked(bridge: Bridge) -> None:
    """With an answer that fits the contract. ``OST_COVERAGE`` names a folder for the numbers."""
    contract = bridge.contract()
    folder = os.environ.get("OST_COVERAGE")
    if folder:
        numbers = {call: bridge.succeeded[name] for name, call in contract.items()}
        Path(folder, f"{bridge.stand.version}.json").write_text(json.dumps(numbers, indent=1))
    assert [call for name, call in contract.items() if not bridge.succeeded[name]] == []
