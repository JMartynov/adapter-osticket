"""The helpdesk is off before a write: also when only a check before it finds out, the core hears
that nothing was sent. Otherwise a change that never left would wait for a person."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import httpx
import pytest
from emulated import Wired, wire
from saf_adapter_sdk import TransientNetworkError, WriteNotSentError
from saf_adapter_sdk.conformance_replies import reply_request
from test_field_changes import CLOSE, on, request


def _switch_off(w: Wired, monkeypatch: pytest.MonkeyPatch) -> None:
    async def nobody(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("off")

    for client in (w.adapter.bridge.reading, w.adapter.bridge._action_client()):
        if client is not None:
            monkeypatch.setattr(client._http._transport, "handle_async_request", nobody)


async def _note(w: Wired) -> Callable[[], Awaitable[object]]:
    w.adapter.bridge.reading.before_use = w.adapter.bridge.health  # as with ``installation_id``
    return lambda: w.adapter.add_internal_note(w.ticket, "x", "saf-test-0001")


async def _change(w: Wired) -> Callable[[], Awaitable[object]]:
    wanted = request(w, CLOSE).model_copy(update={"test_only": True})
    return lambda: w.adapter.apply_metadata_change(wanted)


async def _reply(w: Wired) -> Callable[[], Awaitable[object]]:
    wanted = reply_request(await w.adapter.get_reply_context(w.ticket), "Hello")
    return lambda: w.adapter.send_customer_reply(wanted)


@pytest.mark.parametrize(
    ("make", "prepare"),
    [(wire, _note), (on, _change), (lambda: wire(replies=True), _reply)],
    ids=["note", "change", "reply"],
)
@pytest.mark.parametrize("used_before", [False, True])
def test_a_write_that_could_not_even_be_checked_was_not_sent(
    make: Callable[[], Wired],
    prepare: Callable[[Wired], Awaitable[Callable[[], Awaitable[object]]]],
    used_before: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = make()

    async def run() -> None:
        write = await prepare(w)
        if used_before:
            await w.adapter.get_capabilities()
        _switch_off(w, monkeypatch)
        with pytest.raises(WriteNotSentError):
            await write()

    asyncio.run(run())


def test_a_read_stays_a_network_error(monkeypatch: pytest.MonkeyPatch) -> None:
    w = wire()
    _switch_off(w, monkeypatch)
    with pytest.raises(TransientNetworkError):
        asyncio.run(w.adapter.get_ticket_bundle(w.ticket))
