"""Every endpoint on a real osTicket, compared with the emulator (OT-05).

uv run python docker/stand.py endpoints all     # the four versions, then the table
"""

from __future__ import annotations

import pytest
from bridge import conftest
from bridge_client import Bridge
from scenarios import SCENARIOS
from suite import note_result, noted, play
from targets import EmulatorTarget, differences

#: The same stand as for the plugin's own tests: started for the run and removed after it.
bridge = conftest.bridge


@pytest.mark.osticket_docker
@pytest.mark.parametrize("operation", SCENARIOS)
def test_real_osticket_and_the_emulator_answer_the_same(bridge: Bridge, operation: str) -> None:
    version = bridge.stand.version
    note_result(version, operation, None)
    seen = play(bridge, operation)
    emulated = play(EmulatorTarget(version), operation)
    found = differences(noted(seen), noted(emulated))
    assert not found, "\n".join(found)
    note_result(version, operation, seen)
