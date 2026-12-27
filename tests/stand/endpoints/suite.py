"""Plays a scenario of :mod:`scenarios` on one target and notes the result for the table (OT-05)."""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Any

import pytest
import results
import run_scenarios  # noqa: F401 - adds its scenarios
import search_scenarios  # noqa: F401 - adds its scenarios
from bridge_client import SIBLING, Bridge, Run
from scenarios import SCENARIOS, Seen, common
from targets import VERSIONS, EmulatorTarget

DOCS = Path(os.environ.get("SAF_BRIDGE_DOCS") or SIBLING)
if not (DOCS / "openapi.yaml").is_file():
    if os.environ.get("SAF_REQUIRE_BRIDGE_DOCS") == "1":
        raise RuntimeError(f"the contract is missing: {DOCS}")
    pytest.skip("no checkout of osticket-ai-bridge", allow_module_level=True)

READING = {"reading"}
ACTION = {"action"}
#: Which key opens an operation, where it is not only the reading key.
KEYS = {
    "getHealth": READING | ACTION,
    "changeMetadata": READING | ACTION,
    "getReplyContext": READING | ACTION,
    "sendReply": ACTION,
    "findReply": ACTION,
}


def _operations() -> dict[str, tuple[str, str]]:
    """Every operation of the contract: id, method and path."""
    specs = EmulatorTarget(VERSIONS[-1])._specs
    return {
        operation["operationId"]: (method.upper(), path)
        for spec in specs.values()
        for path, item in spec["paths"].items()
        for method, operation in item.items()
        if method in ("get", "post", "put", "patch", "delete")
    }


OPERATIONS = _operations()


def play(bridge: Bridge, operation: str) -> Seen:
    """The scenario and the common refusals, with new objects that are removed afterwards."""
    run = Run(bridge, f"t{secrets.token_hex(5)}")
    seen = Seen(run)
    method, path = OPERATIONS[operation]
    keys = {"test"} if path.startswith("/__test__") else KEYS.get(operation, READING)
    try:
        common(seen, method, path, keys)
        SCENARIOS[operation](seen)
        # The same rule as for the plugin's own tests: it answered with success as described.
        names = [n for n in bridge.contract() if n.split()[0] == operation]
        assert names and all(bridge.succeeded[n] for n in names), operation
    finally:
        try:
            bridge.setup()
        finally:
            assert bridge.test("DELETE", f"/runs/{run.id}")["left"] == []
    return seen


def note_result(target: str, operation: str, seen: Seen | None) -> None:
    """For the table of ``docker/results.py``. ``None``: begun, and failed unless noted again."""
    for name, (method, path) in OPERATIONS.items():
        if name not in results.read("operations"):
            results.note("operations", name, {"address": f"{method} {path}"})
    result = {"passed": seen is not None, "checks": len(seen.notes) if seen else 0}
    results.note(target, operation, result)


def noted(seen: Seen) -> dict[str, Any]:
    return {f"{n:02} {what}": value for n, (what, value) in enumerate(seen.notes)}
