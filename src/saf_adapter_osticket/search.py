"""Ticket search, list and count (``TicketSearch``, adapter API 1.3) on the bridge's contract 1.1.

*Updated* means the last contact with the customer in every list: the bridge orders and filters by
it. osTicket's own time of change also moves when a colleague only opens a ticket.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from saf_adapter_sdk import (
    CapabilityNotSupportedError,
    StatusCount,
    TicketPage,
    TicketQuery,
    ValidationAdapterError,
)

from . import mapper, wire
from .bridge import Bridge, is_id
from .changes import utc_seconds
from .errors import SearchTimeoutError

MAX_IDS = 200
#: As a person types it; osTicket's numbers have at most 20 characters.
_NUMBER = re.compile(r"#?([0-9]{1,20})")
_SORT = {"updated_desc": "contact_desc", "updated_asc": "contact_asc"}
_TIMES = {
    "created_after": "created_from",
    "created_before": "created_to",
    "updated_after": "contact_from",
    "updated_before": "contact_to",
}
#: The bridge takes no other times, and no ticket is older or newer.
_FIRST = datetime(1970, 1, 2, tzinfo=UTC)
_LAST = datetime(2038, 1, 18, tzinfo=UTC)
#: The bridge's names in words for a person.
_WORDS = {
    "number": "ticket number",
    "subject": "subject",
    "messages": "customer messages",
    "replies": "replies to the customer",
}


class Search:
    def __init__(self, bridge: Bridge, scopes: Mapping[str, str]) -> None:
        self._bridge = bridge
        self._scopes = scopes

    async def page(self, query: TicketQuery) -> TicketPage:
        await self._require()
        asked = self._filters(query)
        if asked.get("department_ids") == []:
            return TicketPage(total=0, may_lag=False)
        asked |= {"sort": _SORT[query.sort], "limit": query.limit}
        if query.cursor is not None:
            asked["cursor"] = query.cursor
        found = await self._found(asked)
        is_whole = query.cursor is None and found.next_cursor is None
        return TicketPage(
            items=[mapper.list_item(t, self._scopes) for t in found.items],
            next_cursor=found.next_cursor,
            # Counting can take as long as the search, so it is not done for every page.
            total=len(found.items) if is_whole else None,
            searched_fields=_searched(found.search, query.text),
            may_lag=found.search is not None and not found.search.is_index_complete,
        )

    async def _found(self, asked: dict[str, Any]) -> wire.TicketList:
        """osTicket cannot search a short number such as ``12``. Then it can still be the visible
        number of a ticket; the core looks up its id itself."""
        number = _NUMBER.fullmatch(asked.get("text", "").strip())
        try:
            return await self._bridge.reading.ask("/tickets/search", wire.TicketList, asked)
        except SearchTimeoutError:
            raise  # an empty answer would look certain
        except ValidationAdapterError:
            if number is None:
                raise
        asked = {name: value for name, value in asked.items() if name != "text"}
        asked["number"] = number[1]
        return await self._bridge.reading.ask("/tickets/search", wire.TicketList, asked)

    async def counts(self, query: TicketQuery) -> list[StatusCount]:
        await self._require()
        asked = self._filters(query)
        if asked.get("department_ids") == []:
            return await self._zeros(query)
        found = await self._bridge.reading.ask("/tickets/search/counts", wire.TicketCounts, asked)
        return [
            StatusCount(status_ref=str(c.status_id), state=c.state, count=c.count)
            for c in found.counts
        ]

    async def _require(self) -> None:
        if not (await self._bridge.health()).capabilities.ticket_search:
            raise CapabilityNotSupportedError("the bridge is too old for the ticket search")

    async def _zeros(self, query: TicketQuery) -> list[StatusCount]:
        """The caller may see no department, so nothing is asked about tickets."""
        statuses = (await self._bridge.reading.get("/directory", wire.Directory)).statuses
        return [
            StatusCount(status_ref=str(s.id), state=s.state, count=0)
            for s in statuses
            if query.state in (None, s.state)
            and (not query.status_refs or str(s.id) in query.status_refs)
        ]

    def _filters(self, query: TicketQuery) -> dict[str, Any]:
        """The bridge's filters. No ``department_ids`` in the list: the caller may see none."""
        asked: dict[str, Any] = {}
        if self._scopes:
            asked["department_ids"] = self._departments(query.acl_scopes)
        if query.status_refs:
            asked["status_ids"] = _ids(query.status_refs)
        if query.assigned_staff_ref is not None:
            asked["staff_id"] = _ids([query.assigned_staff_ref])[0]
        if query.unassigned:
            asked["unassigned"] = True
        if query.state is not None:
            asked["state"] = query.state
        if query.text is not None:
            asked["text"] = _clean(query.text)
        return asked | _times(query)

    def _departments(self, acl_scopes: tuple[str, ...]) -> list[int]:
        """The same table that gives a ticket its scope. A department missing there is never
        listed."""
        return _ids([ref for ref, scope in self._scopes.items() if scope in acl_scopes])


def _ids(refs: tuple[str, ...] | list[str]) -> list[int]:
    if not all(map(is_id, refs)):
        raise ValidationAdapterError("a filter names something that osTicket does not have")
    if len(refs) > MAX_IDS:
        raise ValidationAdapterError(f"a filter has more than {MAX_IDS} values")
    return [int(ref) for ref in refs]


def _clean(text: str) -> str:
    """The bridge refuses control characters; between words they mean the same as a space."""
    return "".join(" " if unicodedata.category(c) in ("Cc", "Cs") else c for c in text)


def _times(query: TicketQuery) -> dict[str, str]:
    times = {name: getattr(query, name) for name in _TIMES}
    return {_TIMES[name]: _time(at) for name, at in times.items() if at is not None}


def _time(at: datetime) -> str:
    """Rounded up: osTicket stores whole seconds, so the next one is the first that fits."""
    whole = min(max(at, _FIRST), _LAST)  # before a conversion, which the ends of time do not allow
    return utc_seconds(whole + timedelta(microseconds=-whole.microsecond % 1_000_000))


def _searched(search: wire.SearchInfo | None, text: str | None) -> tuple[str, ...]:
    if search is None:  # no text, or only the number was compared
        return () if text is None else (_WORDS["number"],)
    return tuple(_WORDS.get(name, name) for name in search.fields)
