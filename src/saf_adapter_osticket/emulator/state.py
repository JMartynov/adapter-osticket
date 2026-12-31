"""What all parts of the emulated bridge share: the helpdesk, the switches and the faults."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx

from ..config import EmulatorSettings
from . import requests
from .model import BOT_STAFF_ID, HelpDesk, Role
from .store import Row

_PERMANENT = frozenset(
    {
        "rate_limit",
        "html_answers",
        "bridge_missing",
        "many_related",
        "contract_1_0",
        "contract_1_2",
        "index_incomplete",
    }
)
FAULTS = _PERMANENT | {
    "write_not_sent",
    "write_timeout_after_commit",
    "write_timeout_before_commit",
    "silent_200_no_persist",
    "html_after_commit",
    "internal_error_after_commit",
    "occ_version_bump",
    "reply_timeout_after_commit",
    "reply_crosses",
    "metadata_timeout_after_commit",
    "metadata_silent",
    "busy",
    "server_error",
    "search_busy",
    "search_timeout",
}
MAX_REQUEST_BYTES = 1_000_000
BOT = ("staff", BOT_STAFF_ID)
COLLEAGUE_NOTE = Role("internal_note", ("staff", 5))


class Refused(Exception):  # noqa: N818 - an answer, not a failure
    def __init__(self, code: str, *reasons: str) -> None:
        super().__init__(code)
        self.code = code
        self.reasons = reasons


class Broken(Exception):  # noqa: N818 - PHP failed after the note was stored
    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


Answer = tuple[int, dict[str, Any]] | httpx.Response
Handler = Callable[["Call"], Answer]


class Call:
    """One request after its key was accepted."""

    def __init__(self, request: httpx.Request, key: str, ids: tuple[str, ...]) -> None:
        self.request = request
        self.key = key
        self.ids = ids

    def query(self, *allowed: str) -> requests.Query:
        params = self.request.url.params
        if len(params.multi_items()) != len(params):
            raise ValueError("a parameter is given twice")
        return requests.Query(dict(params), set(allowed))

    def body(self, model: type[requests.Strict]) -> Any:
        if len(self.request.content) > MAX_REQUEST_BYTES:
            raise Refused("PAYLOAD_TOO_LARGE")
        kind = self.request.headers.get("Content-Type", "").split(";")[0]
        try:
            data = json.loads(self.request.content.decode("utf-8"))
        except ValueError:
            raise Refused("INVALID_REQUEST") from None
        if kind != "application/json" or not isinstance(data, dict):
            raise Refused("INVALID_REQUEST")
        return requests.body_of(model, data)


class BridgeState:
    def __init__(self, settings: EmulatorSettings | None = None) -> None:
        settings = settings or EmulatorSettings()
        self.desk = HelpDesk(settings.osticket_version, settings.data_db)
        self.faults = list(settings.faults)
        unknown = set(self.faults) - FAULTS
        if unknown:
            raise ValueError(f"unknown faults: {', '.join(sorted(unknown))}")
        #: Faults of single tickets, from the fixtures.
        self.ticket_faults: dict[int, list[str]] = {}
        self.apply_fields = settings.apply_fields
        self.customer_replies = settings.customer_replies
        self.desk.hold_field = settings.hold_field
        self.test_mode = settings.test_mode
        self.max_attachment_bytes = 25 * 1024 * 1024
        #: Notes stored through the bridge, by ticket.
        self.notes_stored: dict[int, int] = {}

    @property
    def hold_field(self) -> bool:
        return self.desk.hold_field

    @hold_field.setter
    def hold_field(self, on: bool) -> None:
        self.desk.hold_field = on

    def _fault(self, name: str, ticket_id: int | None = None) -> bool:
        """Used up by the request it hits."""
        own = [] if ticket_id is None else self.ticket_faults.get(ticket_id, [])
        for faults in (own, self.faults):
            if name in faults:
                if name not in _PERMANENT:
                    faults.remove(name)
                return True
        return False

    def _mark(self, name: str, found: bool | list[str]) -> Row:
        """Whether the end of a text is missing (contract 1.3). An older plugin does not say it."""
        is_older = {"contract_1_0", "contract_1_2"} & set(self.faults)
        return {} if is_older else {f"{name}_truncated": found}

    def _find(self, number: str) -> Row:
        found = self.desk.store.get("ticket", int(number))
        if found is None or not self.desk.visible(found):
            raise Refused("NOT_FOUND")
        return found

    def _somebody_writes(self, ticket: Row) -> None:
        self.desk.add_entry(ticket, COLLEAGUE_NOTE, "Another person was here.")
