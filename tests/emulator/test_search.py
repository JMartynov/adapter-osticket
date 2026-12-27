"""What the shared scenarios cannot show: faults, an older plugin and the comparison of words."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from saf_adapter_osticket.config import EmulatorSettings
from saf_adapter_osticket.emulator.server import BridgeEmulator
from saf_adapter_osticket.emulator.words import Wanted, folded

PATHS = ("/tickets/search", "/tickets/search/counts")


def ask(emulator: BridgeEmulator, path: str, body: dict[str, Any] | None = None) -> httpx.Response:
    async def call() -> httpx.Response:
        async with emulator.http() as http:
            return await http.request("GET" if body is None else "POST", path, json=body)

    return asyncio.run(call())


def with_fault(name: str) -> BridgeEmulator:
    return BridgeEmulator(EmulatorSettings(faults=(name,)))


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    ("fault", "status", "code"),
    [("search_busy", 503, "BUSY"), ("search_timeout", 504, "SEARCH_TIMEOUT")],
)
def test_only_a_text_search_can_be_too_much(path: str, fault: str, status: int, code: str) -> None:
    emulator = with_fault(fault)
    assert ask(emulator, path, {}).status_code == 200
    assert ask(emulator, path, {"text": "the"}).status_code == 422
    answer = ask(emulator, path, {"text": "word"})
    assert (answer.status_code, answer.json()["error_code"]) == (status, code)
    assert answer.json()["stored"] == "no"
    assert ("retry-after" in answer.headers) == (status == 503)
    assert ask(emulator, path, {"text": "word"}).status_code == 200


def test_an_index_that_is_not_complete_says_so() -> None:
    emulator = with_fault("index_incomplete")
    for _ in range(2):
        search = ask(emulator, PATHS[0], {"text": "word"}).json()["search"]
        assert search["is_index_complete"] is False


def test_an_older_plugin_has_no_search() -> None:
    emulator = with_fault("contract_1_0")
    health = ask(emulator, "/health").json()
    assert health["contract"] == "1.0"
    assert "ticket_search" not in health["capabilities"]
    for path in PATHS:
        assert ask(emulator, path, {}).json()["error_code"] == "NOT_FOUND"


def test_letters_are_equal_as_for_the_database() -> None:
    """Measured on 1.18.5 for every letter below U+2000: no letter is equal here and not there."""
    assert folded("Größe café Ångström İstanbul") == "GROSE CAFE ANGSTROM ISTANBUL"
    assert folded("łódź ошибка ёж") == "ŁODZ ОШИБКА ЕЖ"
    assert folded("й") == folded("Й") != folded("и")
    assert folded("ა") != folded("Ა")


def test_words_of_a_text() -> None:
    wanted = Wanted.of("This read-only, read (db) 2026.1.3 \U00020000ab")
    assert wanted.words == ("read", "only", "2026")
    assert wanted.ignored == ("This", "db", "1", "3", "\U00020000ab")
    assert wanted.in_index("only 2026 reading")
    assert not wanted.in_index("only 2026 unread")
    assert wanted.in_title("commonly 12026 unread")
    assert Wanted.of("x" * 84).words and Wanted.of("abc " + "x" * 85).ignored
    for text in ("", "the of", " ".join(f"word{n}" for n in range(11))):
        with pytest.raises(ValueError, match="text has no word"):
            Wanted.of(text)
