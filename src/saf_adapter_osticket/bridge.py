"""The two connections to one bridge: key R for reading and notes, key A for approved actions."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable

from saf_adapter_sdk import (
    AdapterError,
    AuthError,
    ConnectionFacts,
    NotFoundError,
    ValidationAdapterError,
)
from saf_adapter_sdk.characters import CharacterRanges

from .client import HEALTH, BridgeClient
from .wire import Health

CONTRACT_MAJOR = "1"
_ID = re.compile(r"[1-9][0-9]{0,17}")


def is_id(value: str) -> bool:
    """Only such a value may become part of an address."""
    return _ID.fullmatch(value) is not None


def ticket_path(ticket_id: str) -> str:
    if not is_id(ticket_id):
        raise NotFoundError("no such ticket")
    return f"/tickets/{ticket_id}"


class Bridge:
    def __init__(
        self,
        reading: BridgeClient,
        open_action: Callable[[], BridgeClient | None],
        *,
        installation_id: str | None = None,
        address: str = "",
    ) -> None:
        self.reading = reading
        #: Opened at its first use: until then the key that can send is not even read.
        self._open_action = open_action
        self._action: BridgeClient | None = None
        self._pinned = installation_id
        self.address = address
        self._health: Health | None = None
        self._asking = asyncio.Lock()
        self._failures = 0
        self._last_failure: AdapterError | None = None
        if installation_id is not None:  # not only when the capabilities are asked
            reading.before_use = self.health
        self._action_checked = False

    async def health(self) -> Health:
        """Read once per process: the core reads capabilities at its start. The bridge checks every
        setting itself again with each request, so an old answer never allows more. Who waited while
        a check failed gets that failure too; only a later call asks again."""
        failures_before = self._failures
        async with self._asking:
            if self._health is None:
                if self._last_failure is not None and self._failures > failures_before:
                    raise self._last_failure
                self._health = await self._first_health()
            return self._health

    async def _first_health(self) -> Health:
        try:
            return await self._checked(self.reading, "reading")
        except AdapterError as error:
            self._failures += 1
            self._last_failure = error
            raise

    async def action(self) -> BridgeClient:
        """The connection for approved actions; both keys must lead to the same helpdesk."""
        client = self._action_client()
        if client is None:
            raise AuthError("this process has no key for approved actions")
        if not self._action_checked:
            own = await self.health()
            other = await self._checked(client, "action")
            if other.installation_id != own.installation_id:
                raise AuthError("the two keys lead to different osTicket installations")
            self._action_checked = True
        return client

    async def action_health(self) -> Health:
        """Asked now with the action key: which installation, and whether it is in test mode."""
        return await self._checked(await self.action(), "action")

    def _action_client(self) -> BridgeClient | None:
        if self._action is None:
            self._action = self._open_action()
        return self._action

    async def for_replies(self) -> tuple[BridgeClient, bool]:
        """The reply context is the same for both keys; only key A shows the addresses."""
        if self._action_client() is None:
            return self.reading, False
        return await self.action(), True

    async def _checked(self, client: BridgeClient, kind: str) -> Health:
        health = await client.get(HEALTH, Health)
        if health.contract.split(".")[0] != CONTRACT_MAJOR:
            raise ValidationAdapterError(f"the bridge speaks contract {health.contract}, not 1.x")
        if health.key != kind:
            raise AuthError(f"the {kind} key is configured with another kind of key")
        if self._pinned is not None and health.installation_id != self._pinned:
            raise AuthError("the address leads to another osTicket installation than configured")
        return health

    async def unstorable(self) -> CharacterRanges:
        pairs = (await self.health()).capabilities.unstorable_characters
        return tuple((int(a[2:], 16), int(b[2:], 16)) for a, b in pairs)

    def connection(self) -> ConnectionFacts:
        """The emulator only if every connection in use leads there."""
        if self._action is not None and self._action.connection.emulator is not True:
            return ConnectionFacts()
        return self.reading.connection

    async def aclose(self) -> None:
        await self.reading.aclose()
        if self._action is not None:
            await self._action.aclose()
