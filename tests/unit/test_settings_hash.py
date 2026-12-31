"""The hash of the settings: other data gives another hash, a key or a time does not."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from saf_adapter_osticket.adapter import create_adapter


def _hash(**settings: Any) -> str:
    found = asyncio.run(create_adapter(settings).get_capabilities()).settings_sha256
    assert found is not None and len(found) == 64
    return found


@pytest.mark.parametrize(
    "changed",
    [
        {"customer_fields": {"plan": "Plan"}},
        {"department_scopes": {"1": "support"}},
        {"max_messages": 200},
        {"attachment_downloads_enabled": True},
    ],
)
def test_other_data_gives_another_hash(changed: dict[str, Any]) -> None:
    assert _hash(**changed) != _hash()
    assert _hash(**changed) == _hash(**changed)


@pytest.mark.parametrize(
    "changed",
    [{"timeout_sec": 3.0}, {"reading_key_env": "FAKE_OTHER_NAME"}, {"get_max_attempts": 1}],
)
def test_what_does_not_change_the_data_does_not_count(changed: dict[str, Any]) -> None:
    assert _hash(**changed) == _hash()
