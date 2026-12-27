"""Every endpoint of the bridge on the emulator, as each osTicket version (OT-05). The same suite
runs against real ones in ``tests/stand/endpoints``."""

from __future__ import annotations

import pytest
from scenarios import SCENARIOS
from suite import OPERATIONS, note_result, play
from targets import VERSIONS, EmulatorTarget


def test_every_operation_of_the_contract_has_a_scenario() -> None:
    assert set(SCENARIOS) == set(OPERATIONS)


def test_objects_are_removed_even_if_the_settings_cannot_be_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = EmulatorTarget(VERSIONS[0])

    def broken(**changes: str | bool) -> None:
        raise RuntimeError("no answer")

    monkeypatch.setattr(target, "setup", broken)
    with pytest.raises(RuntimeError, match="no answer"):
        play(target, "seed")
    assert target.emulator.desk.store.all("ticket") == []


@pytest.mark.parametrize("version", VERSIONS)
@pytest.mark.parametrize("operation", SCENARIOS)
def test_emulator(operation: str, version: str) -> None:
    target = f"emulator-{version}"
    note_result(target, operation, None)
    note_result(target, operation, play(EmulatorTarget(version), operation))
