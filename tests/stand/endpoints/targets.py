"""The five targets of the shared suite behind one interface: an emulator or a Docker stand."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

import httpx
import stand
from bridge_client import Bridge, Keys, _load

from saf_adapter_osticket.config import EmulatorSettings
from saf_adapter_osticket.emulator.model import BOT_STAFF_ID
from saf_adapter_osticket.emulator.server import BridgeEmulator

FIELDS = ("status", "priority", "department", "staff", "team")
VERSIONS = ("1.16.6", "1.17.9", "1.18.1", "1.18.5")
#: Kept exactly when answers are compared: osTicket installs the same values everywhere.
_SAME_EVERYWHERE = frozenset({"status_id", "priority_id", "topic_id", "sla_id"})
_CHANGING = {
    "message": "<message>",
    "request_id": "<request>",
    "bridge_version": "<version>",
    "php_version": "<version>",
    "installation_id": "<installation>",
    "next_cursor": "<cursor>",
    "sender": "<sender>",
}
_NUMBER = re.compile(r"\[#\d+\]")
_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


class EmulatorTarget(Bridge):
    """The emulator, asked with the same client and checked against the same OpenAPI files."""

    def __init__(self, version: str) -> None:
        settings = EmulatorSettings.model_validate({"osticket_version": version})
        self.emulator = BridgeEmulator(settings)
        self.emulator.max_attachment_bytes = 1024 * 1024  # as the stands are set up
        self.stand = stand.Stand(version)  # only its version is used, nothing is started
        keys = self.emulator.keys
        self.keys = Keys(reading=stand.Secret(keys["reading"]), action=stand.Secret(keys["action"]))
        self._test_key = stand.Secret(keys["test"])
        self._http = httpx.Client(
            transport=httpx.MockTransport(self.emulator.handle), base_url="https://emulator.invalid"
        )
        self._specs = {"product": _load("openapi.yaml"), "test": _load("openapi-test.yaml")}
        self.succeeded = Counter()
        self.ids = self.setup()

    def hide(self, ticket_id: int) -> None:
        desk = self.emulator.desk
        desk.store.rows["ticket"][ticket_id]["department_id"] = self.ids["hidden_department"]
        desk.store.save("ticket", ticket_id)

    def mark_overdue(self, ticket_id: int) -> None:
        desk = self.emulator.desk
        desk.store.rows["ticket"][ticket_id]["is_overdue"] = True
        desk.store.save("ticket", ticket_id)

    def try_setup(self, **changes: str | bool) -> dict[str, Any]:
        on = [name for name in FIELDS if changes.get(f"apply_{name}")]
        chosen = EmulatorSettings.model_validate({"apply_fields": on})
        self.emulator.apply_fields = chosen.apply_fields
        self.emulator.customer_replies = changes.get("customer_replies") is True
        self.emulator.hold_field = "hold_field" in changes
        departments = {d["name"]: d["id"] for d in self.emulator.desk.directory["departments"]}
        return {
            "settings": {"saved": True, "errors": []},
            "bot": BOT_STAFF_ID,
            "agent": 5,
            "open_department": departments["Maintenance"],
            "hidden_department": departments["Hidden from the bot"],
        }


#: Several names for ids of one kind.
_KIND = {
    "note_id": "entry",
    "after_entry_id": "entry",
    "recipient_id": "user",
    "origin_ticket_id": "ticket",
    "department_ids": "department",
}


_MISSING = "<missing>"
_VALUES = ("from", "to", "old_value", "new_value")


class Same:
    """Replaces what differs from target to target by its order of appearance. Two equal version
    tokens stay equal, a new one stays new; an id leads to the same object as before."""

    def __init__(self, run_id: str) -> None:
        self._run_id = run_id
        self._known: dict[str, list[Any]] = {}

    def of(self, value: Any, name: str = "") -> Any:
        if name == "is_index_complete":  # set by osTicket's scheduled task, some time after a start
            return "<yes or no>"
        if isinstance(value, dict):
            return self._object(value, name)
        if isinstance(value, list):
            return [self.of(v, name) for v in value]
        if isinstance(value, str):
            return self._text(value, name)
        return self._number(value, name)

    def _object(self, value: dict[str, Any], name: str) -> dict[str, Any]:
        if name == "staff_names":  # by id, and with the helpdesk's own names
            return {self._numbered("staff", int(k)): "<name>" for k in value}
        if value.get("field"):
            value = self._change(value)
        if set(value) == {"type", "id"}:  # a person
            return {"type": value["type"], "id": self._number(value["id"], f"{value['type']}_id")}
        return {k: self.of(v, k) for k, v in sorted(value.items())}

    def _number(self, value: Any, name: str) -> Any:
        """Numbers that are ids; other numbers, truth values and ``None`` stay."""
        is_id = name.endswith(("_id", "_ids")) and name not in _SAME_EVERYWHERE
        if is_id and isinstance(value, int):
            return self._numbered(_KIND.get(name, name.removesuffix("_id")), value)
        return value

    def _change(self, value: dict[str, Any]) -> dict[str, Any]:
        """The values of a change or an event are ids of what its ``field`` names."""
        kind = value["field"].removesuffix("_id")
        if kind not in ("staff", "team", "department"):
            return value
        ids = {n: v for n in _VALUES if (v := value.get(n)) is not None}
        return value | {n: self._numbered(kind, int(v)) for n, v in ids.items()}

    def _text(self, value: str, name: str) -> str:
        if name in _CHANGING:
            return _CHANGING[name] if value else ""
        if _TIME.fullmatch(value):
            return "<time>"
        if name == "number" or name.endswith(("_token", "new_version")):
            return self._numbered(name.removeprefix("new_").removesuffix("_token"), value)
        return _NUMBER.sub("[#<number>]", value.replace(self._run_id, "<run>"))

    def _numbered(self, kind: str, value: Any) -> str:
        known = self._known.setdefault(kind, [])
        if value not in known:
            known.append(value)
        return f"<{kind} {known.index(value) + 1}>"


def _leaves(value: Any, where: str = "") -> dict[str, Any]:
    """Every single value by its place, such as ``.ticket.related[0].relation``."""
    if isinstance(value, dict):
        parts = {f"{where}.{name}": part for name, part in value.items()}
    elif isinstance(value, list):
        parts = {f"{where}[{n}]": part for n, part in enumerate(value)}
    else:
        parts = {}
    if not parts:
        return {where: value}
    found: dict[str, Any] = {}
    for place, part in parts.items():
        found |= _leaves(part, place)
    return found


def differences(real: Any, emulated: Any) -> list[str]:
    """Every place where two noted answers differ, readable."""
    left, right = _leaves(real), _leaves(emulated)
    places = [p for p in left | right if left.get(p, _MISSING) != right.get(p, _MISSING)]
    return [
        f"{p}: osTicket {left.get(p, _MISSING)!r}, emulator {right.get(p, _MISSING)!r}"
        for p in places
    ]
