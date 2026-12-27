"""Internal notes and field changes (contract, section 7)."""

from __future__ import annotations

from collections.abc import Mapping
from itertools import chain
from typing import Any

import httpx

from . import requests, text
from .model import TARGETS, Role, now, stamp
from .state import BOT, Answer, BridgeState, Broken, Call, Refused
from .store import Row

#: Order in which osTicket applies field changes (contract, section 7).
_ORDER = ("department_id", "team_id", "staff_id", "priority_id", "status_id")

#: What osTicket records for each field except the status.
_EVENT = {
    "department_id": "transferred",
    "staff_id": "assigned",
    "team_id": "assigned",
    "priority_id": "edited",
}


class Notes(BridgeState):
    def _note(self, call: Call) -> Answer:
        ticket = self._find(call.ids[0])
        note: requests.Note = call.body(requests.Note)
        if text.has_control(note.body):
            raise ValueError("control characters")
        if self._fault("busy"):
            raise Refused("BUSY")
        if self._fault("write_timeout_before_commit", ticket["id"]):
            raise httpx.ReadTimeout("emulated: nothing stored", request=call.request)
        earlier = self._note_with(ticket, note.correlation_id)
        if earlier is not None:
            return 200, self._note_result(ticket, earlier, note, existed=True)
        self._check_ticket(ticket, note)
        entry = self._store(ticket, note)
        self._after_commit(call, ticket["id"])
        return 201, self._note_result(ticket, entry, note, existed=False)

    def _note_with(self, ticket: Row, correlation_id: str) -> Row | None:
        notes = (e for e in self.desk.entries(ticket) if self.desk.mark(e) == correlation_id)
        return next(notes, None)

    def _store(self, ticket: Row, note: requests.Note) -> Row:
        value = self._stored_text(note)
        if self._fault("silent_200_no_persist", ticket["id"]):
            return {"id": 999_999, "created_at": stamp(now())}
        # The mark is part of the same insert as the text.
        value = f"{value}\n\n[ref:{note.correlation_id}]"
        entry = self.desk.add_entry(ticket, Role("internal_note", BOT), value, channel="other")
        self.notes_stored[ticket["id"]] = self.notes_stored.get(ticket["id"], 0) + 1
        return entry

    def _check_ticket(self, ticket: Row, note: requests.Note) -> None:
        checks = {
            "ticket_archived": self.desk.state(ticket) == "archived",
            "ticket_merged": ticket["merged_into"] is not None,
        }
        for label, holds in checks.items():
            if holds:
                raise Refused("ACTION_NOT_POSSIBLE", label)
        if self._fault("occ_version_bump", ticket["id"]):
            self._somebody_writes(ticket)
        self._check_version(ticket, note.expected_version)

    def _check_version(self, ticket: Row, expected: str | None) -> None:
        """``None`` is given on purpose: a hand-off card or a repeat."""
        if expected not in (None, self.desk.version_token(ticket)):
            raise Refused("STALE_CONTEXT")

    def _stored_text(self, note: requests.Note) -> str:
        body = text.white_space(text.readable(note.body, self.desk.version))
        value = text.stored(body)
        if not body or len(value.encode()) > text.MAX_BYTES:
            raise ValueError("length")
        return value

    def _after_commit(self, call: Call, ticket_id: int) -> None:
        if self._fault("write_timeout_after_commit", ticket_id):
            raise httpx.ReadTimeout("emulated: the answer is lost", request=call.request)
        if self._fault("html_after_commit", ticket_id):
            raise Broken(200)
        if self._fault("internal_error_after_commit", ticket_id):
            raise Broken(500)

    def _note_result(self, ticket: Row, entry: Row, note: requests.Note, *, existed: bool) -> Row:
        changed = bool(text.lost(note.body, self.desk.version)) and not existed
        return {
            "ok": True,
            "note_id": entry["id"],
            "ticket_id": ticket["id"],
            "correlation_id": note.correlation_id,
            "already_existed": existed,
            "text_changed": changed,
            "new_version": self.desk.version_token(ticket),
            "created_at": entry["created_at"],
        }


class FieldChanges(BridgeState):
    def _metadata(self, call: Call) -> Answer:
        ticket = self._find(call.ids[0])
        asked: requests.Metadata = call.body(requests.Metadata)
        applying = asked.mode == "apply"
        if applying:
            self._check_apply_allowed(call.key)
        if asked.expected_version != self.desk.version_token(ticket):
            raise Refused("STALE_CONTEXT")
        wanted = asked.set.given()
        changes = self._differences(ticket, wanted)
        refused = self._refusals(ticket, wanted, changes)
        if applying:
            self._check_apply(ticket, asked, refused)
            self._apply(call, ticket, changes)
        return 200, {
            "ok": True,
            "ticket_id": ticket["id"],
            "dry_run": not applying,
            "changes": changes,
            "refused": refused,
            "staff_names": self._staff_names(call.key, changes),
            "new_version": self.desk.version_token(ticket),
        }

    @staticmethod
    def _differences(ticket: Row, wanted: Mapping[str, Any]) -> list[Row]:
        return [
            {"field": name, "from": ticket[name], "to": wanted[name]}
            for name in _ORDER
            if name in wanted and ticket[name] != wanted[name]
        ]

    def _check_apply_allowed(self, key: str) -> None:
        if key != "action":
            raise Refused("KEY_NOT_ALLOWED")
        if not self.apply_fields:
            raise Refused("FEATURE_DISABLED")

    @staticmethod
    def _staff_names(key: str, changes: list[Row]) -> dict[str, str]:
        """Only for the approver's screen."""
        if key != "action":
            return {}
        pairs = [(c["from"], c["to"]) for c in changes if c["field"] == "staff_id"]
        return {str(i): f"Test Agent {i}" for i in chain(*pairs) if i is not None}

    def _refusals(self, ticket: Row, wanted: Mapping[str, Any], changes: list[Row]) -> list[str]:
        checks = {
            "locked": ticket["locked_by"] is not None,
            "ticket_archived": self.desk.state(ticket) == "archived",
            "ticket_merged": ticket["merged_into"] is not None,
        }
        labels = [label for label, holds in checks.items() if holds]
        labels += [f"field_not_enabled:{name}" for name in wanted if not self._is_enabled(name)]
        for change in changes:
            labels += self._target_refusals(ticket, change)
        return list(dict.fromkeys(labels))

    def _is_enabled(self, name: str) -> bool:
        return name.removesuffix("_id") in self.apply_fields

    def _target_refusals(self, ticket: Row, change: Row) -> list[str]:
        name, value = change["field"], change["to"]
        table, id_name = TARGETS[name]
        target = next((r for r in self.desk.directory[table] if r[id_name] == value), None)
        if target is None:
            return ["target_not_available"]
        if name == "status_id":
            return self._status_refusals(ticket, target["state"])
        assigning = name in ("staff_id", "team_id")
        return ["ticket_closed"] if assigning and self.desk.state(ticket) == "closed" else []

    @staticmethod
    def _status_refusals(ticket: Row, state: str) -> list[str]:
        if state == "closed":
            return list(ticket["closing_refused"])
        return [] if state == "open" else ["status_not_allowed"]

    @staticmethod
    def _check_apply(ticket: Row, asked: requests.Metadata, refused: list[str]) -> None:
        """Everything is checked before the first change."""
        assert asked.expected_from is not None
        assert asked.not_after is not None
        expected = asked.expected_from.given()
        if {name: ticket[name] for name in expected} != expected:
            raise Refused("STALE_CONTEXT")
        if refused:
            raise Refused("ACTION_NOT_POSSIBLE", *refused)
        if now() >= requests.time_of(asked.not_after):
            raise Refused("ACTION_NOT_POSSIBLE", "approval_expired")

    def _apply(self, call: Call, ticket: Row, changes: list[Row]) -> None:
        if self._fault("metadata_silent"):
            return
        for change in changes:
            self._change(ticket, change)
        if self._fault("metadata_timeout_after_commit"):
            raise httpx.ReadTimeout("emulated: the answer is lost", request=call.request)

    def _change(self, ticket: Row, change: Row) -> None:
        name, value = change["field"], change["to"]
        was_closed = self.desk.state(ticket) == "closed"
        if name == "status_id":
            self.desk.set_status(ticket, value)  # the bridge leaves the assignment as it is
            self.desk.add_status_event(ticket, was_closed, BOT)
            return
        ticket[name] = value
        if name == "department_id" and was_closed:  # a transfer reopens
            self.desk.set_status(ticket, 1)
        self._record(ticket, change)

    def _record(self, ticket: Row, change: Row) -> None:
        name, value = change["field"], change["to"]
        values = {"field": name.removesuffix("_id"), "new_value": str(value)}
        if name == "priority_id":  # the only field whose old value osTicket records
            values["old_value"] = _text(change["from"])
        self.desk.add_event(ticket, _EVENT[name], BOT, **values)


def _text(value: int | None) -> str | None:
    return None if value is None else str(value)
