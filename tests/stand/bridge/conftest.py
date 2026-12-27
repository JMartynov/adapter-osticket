"""One stand with the plugin for all tests in this folder (T-08).

``python docker/stand.py bridge <version>`` starts and removes it. With ``OST_REUSE=1`` a stand
that runs already is used and left running, which is quicker while working on the plugin.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator

import pytest
import stand
from bridge_client import Bridge, Run


@pytest.fixture(scope="session")
def bridge() -> Iterator[Bridge]:
    one = stand.Stand(os.environ["OST_STAND"], tmpfs=os.environ.get("OST_TMPFS") == "1")
    reuse = os.environ.get("OST_REUSE") == "1" and bool(one.leftovers())
    if not reuse:
        if one.leftovers() and os.environ.get("OST_REPLACE") != "1":
            pytest.fail(f"a stand for {one.version} exists already; it is left untouched")
        one.down()
    try:
        if not reuse:
            one.up()
        yield Bridge(one, one.write_env()["OST_BRIDGE_TEST_KEY"])
    finally:
        if not reuse:
            one.down()


@pytest.fixture
def run(bridge: Bridge) -> Iterator[Run]:
    """Made-up tickets of one test. Its cleanup must leave nothing behind."""
    one = Run(bridge, f"t{secrets.token_hex(5)}")
    yield one
    assert bridge.test("DELETE", f"/runs/{one.id}")["left"] == []


@pytest.fixture
def switched_on(bridge: Bridge) -> Iterator[Bridge]:
    """Everything that is off after installation is on for one test."""
    fields = ("status", "priority", "department", "staff", "team")
    bridge.setup(
        customer_replies=True, hold_field="on_hold", **{f"apply_{name}": True for name in fields}
    )
    yield bridge
    bridge.setup()
