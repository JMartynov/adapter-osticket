"""What a client is really connected to (core ADR-013, section 9): read from the transport in use,
never from a setting. A real osTicket, also one in Docker on this computer, is no emulator."""

from __future__ import annotations

from collections.abc import Callable

import httpx
from saf_adapter_sdk import IN_PROCESS, ConnectionFacts


class EmulatorTransport(httpx.MockTransport):
    """Hands every request to the bridge emulator in this process; nothing goes to a network."""

    def __init__(
        self,
        handler: Callable[[httpx.Request], httpx.Response],
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(handler)
        self._on_close = on_close

    async def aclose(self) -> None:
        if self._on_close is not None:
            self._on_close()


def connection_of(http: httpx.AsyncClient) -> ConnectionFacts:
    """The emulator only if this very client can do nothing but use its transport. A wrapper, a
    subclass or an extra route could pass requests on, so none of them is proof."""
    plain = type(http) is httpx.AsyncClient and type(http._transport) is EmulatorTransport
    if plain and not http._mounts:
        return ConnectionFacts(emulator=True, address=IN_PROCESS)
    return ConnectionFacts()
