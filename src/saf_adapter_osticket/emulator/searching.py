"""Finding and counting tickets (contract 1.1, ``POST /tickets/search`` and its counts)."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from collections import Counter
from typing import NamedTuple

from . import requests, text
from .model import last_contact
from .state import Answer, BridgeState, Call, Refused
from .store import Row
from .words import Wanted

_EXCERPT = 2000
_FIELDS = ("number", "subject", "messages", "replies")
#: Fields of an item that the bridge returns as they are stored.
_ITEM_FIELDS = (
    "number",
    "subject",
    "status_id",
    "priority_id",
    "department_id",
    "staff_id",
    "team_id",
    "due_at",
    "is_overdue",
    "created_at",
    "changed_at",
)


class Position(NamedTuple):
    """Place in the list: time of the last contact, then the ticket's id."""

    contact: str
    ticket_id: int

    def cursor(self, fingerprint: str) -> str:
        value = json.dumps({"v": 2, "p": self, "q": fingerprint})
        return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")

    @classmethod
    def of(cls, cursor: str, fingerprint: str) -> Position:
        try:
            padded = cursor + "=" * (-len(cursor) % 4)
            value = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
            contact, ticket_id = value["p"]
        except (binascii.Error, KeyError, TypeError):
            raise ValueError("cursor") from None
        if value.get("q") != fingerprint:
            raise ValueError("a cursor of other filters")
        return cls(str(contact), int(ticket_id))


class Searching(BridgeState):
    def _search(self, call: Call) -> Answer:
        asked: requests.TicketSearch = call.body(requests.TicketSearch)
        mark = _fingerprint(asked)
        after = Position.of(asked.cursor, mark) if asked.cursor is not None else None
        found, info = self._matching(asked)
        newest_first = asked.sort == "contact_desc"
        places = sorted((_position(t) for t in found), reverse=newest_first)
        if after is not None:
            places = [p for p in places if (p < after if newest_first else p > after)]
        page, more = places[: asked.limit], len(places) > asked.limit
        tickets = self.desk.store.rows["ticket"]
        return 200, {
            "ok": True,
            "items": [self._item(tickets[place.ticket_id]) for place in page],
            "next_cursor": page[-1].cursor(mark) if more else None,
            "has_more": more,
            "search": info,
        }

    def _counts(self, call: Call) -> Answer:
        asked: requests.TicketFilter = call.body(requests.TicketFilter)
        found, info = self._matching(asked)
        numbers = Counter(ticket["status_id"] for ticket in found)
        counts = [
            {"status_id": s["id"], "state": s["state"], "count": numbers[s["id"]]}
            for s in sorted(self.desk.directory["statuses"], key=lambda s: int(s["id"]))
            if s["state"] != "deleted" and asked.wants_status(s["id"], s["state"])
        ]
        return 200, {"ok": True, "counts": counts, "total": len(found), "search": info}

    def _matching(self, asked: requests.TicketFilter) -> tuple[list[Row], Row | None]:
        """The same rule for the list and for the numbers."""
        found = [t for t in self.desk.visible_tickets() if self._fits(asked, t)]
        if asked.text is None:
            return found, None
        wanted = Wanted.of(asked.text, can_compose=text.has_composer(self.desk.version))
        if self._fault("search_busy"):
            raise Refused("BUSY")
        if self._fault("search_timeout"):
            raise Refused("SEARCH_TIMEOUT")
        info = {
            "fields": list(_FIELDS),
            "ignored_words": list(wanted.ignored),
            "is_index_complete": not self._fault("index_incomplete"),
        }
        return [t for t in found if self._has(wanted, t)], info

    def _fits(self, asked: requests.TicketFilter, ticket: Row) -> bool:
        """A merged ticket is left out, unless its number is asked for."""
        if ticket["merged_into"] is not None and asked.number is None:
            return False
        state, contact = self.desk.state(ticket), _position(ticket).contact
        return asked.fits(ticket, state) and asked.fits_times(ticket["created_at"], contact)

    def _has(self, wanted: Wanted, ticket: Row) -> bool:
        """All words in one message or reply, or all in number and subject. Notes and form fields
        never decide."""
        if wanted.in_title(f"{ticket['number']} {ticket['subject']}"):
            return True
        return any(
            wanted.in_index(f"{entry.get('title', '')} {self.desk.plain(entry)}")
            for entry in self.desk.entries(ticket)
            if entry["kind"] != "internal_note"
        )

    def _item(self, ticket: Row) -> Row:
        entries = self.desk.entries(ticket)
        messages = [e for e in entries if e["kind"] == "client"]
        answered = max((e["id"] for e in entries if e["kind"] == "staff"), default=0)
        first = self.desk.plain(messages[0]) if messages else ""
        waiting = (e["created_at"] for e in messages if e["id"] > answered)
        return {name: ticket[name] for name in _ITEM_FIELDS} | {
            **self._mark("subject", text.is_column_full(ticket["subject"])),
            "ticket_id": ticket["id"],
            "state": self.desk.state(ticket),
            "excerpt": " ".join(first.split())[:_EXCERPT],
            "last_contact_at": _position(ticket).contact,
            "waiting_since": min(waiting, default=None),
        }


def _position(ticket: Row) -> Position:
    return Position(last_contact(ticket), ticket["id"])


def _fingerprint(asked: requests.TicketSearch) -> str:
    """A cursor belongs to these filters and this order; the page may change its size."""
    value = asked.model_dump_json(exclude={"limit", "cursor"})
    return hashlib.sha256(value.encode()).hexdigest()[:16]
