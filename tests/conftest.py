"""Fixtures for the tests on the emulator; the helpers are in ``emulated.py``."""

import pytest
from emulated import Wired, wire


@pytest.fixture
def wired() -> Wired:
    return wire()
