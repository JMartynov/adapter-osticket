"""The helpdesk behind the emulated bridge: tickets, entries, versions and what osTicket does."""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import hmac
import json
import secrets
from collections.abc import Collection
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

from . import text
from .requests import SeedFile
from .store import Row, Store

BOT_STAFF_ID = 7
SENDER = ("Support", "support@example.test")
#: Values of a fresh emulator. Status, priority and so on as after an osTicket installation.
DIRECTORY: dict[str, list[Row]] = {
    "departments": [
        {"id": 1, "name": "Support", "parent_id": None},
        {"id": 2, "name": "Sales", "parent_id": None},
        {"id": 3, "name": "Maintenance", "parent_id": 1},
        {"id": 4, "name": "Hidden from the bot", "parent_id": None},
    ],
    "teams": [{"id": 1, "name": "Level I Support"}, {"id": 2, "name": "Level II Support"}],
    "topics": [
        {"id": 1, "name": "General Inquiry", "parent_id": None},
        {"id": 2, "name": "Report a Problem", "parent_id": None},
    ],
    "statuses": [
        {"id": 1, "name": "Open", "state": "open"},
        {"id": 2, "name": "Resolved", "state": "closed"},
        {"id": 3, "name": "Closed", "state": "closed"},
        {"id": 4, "name": "Archived", "state": "archived"},
    ],
    "priorities": [
        {"id": 1, "name": "low"},
        {"id": 2, "name": "normal"},
        {"id": 3, "name": "high"},
        {"id": 4, "name": "emergency"},
    ],
    "sla_plans": [{"id": 1, "name": "Default SLA", "grace_hours": 18}],
    "staff_access": [
        {"staff_id": 5, "department_ids": [1, 3], "assigned_only": False},
        {"staff_id": 6, "department_ids": [1], "assigned_only": True},
        {"staff_id": BOT_STAFF_ID, "department_ids": [1, 2, 3], "assigned_only": False},
    ],
}
#: Field of the bridge → list of the directory with its possible values.
TARGETS = {
    "status_id": ("statuses", "id"),
    "priority_id": ("priorities", "id"),
    "department_id": ("departments", "id"),
    "staff_id": ("staff_access", "staff_id"),
    "team_id": ("teams", "id"),
}

#: Part of the version besides the subject, the newest event and the newest entry.
_VERSION_FIELDS = (
    "status_id",
    "department_id",
    "staff_id",
    "team_id",
    "sla_id",
    "topic_id",
    "user_id",
    "priority_id",
    "on_hold",
    "due_at",
    "is_overdue",
    "merged_into",
)


def now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def last_contact(ticket: Row) -> str:
    """The newest message or reply, or the creation. Notes and assignments are no contact (E-29),
    and the entries of a merged ticket do not change its new parent."""
    return str(ticket.get("contact_at", ticket["created_at"]))


#: Object of a run: type, id, key of its fixture.
Made = tuple[str, int, str | None]


class Role(NamedTuple):
    """As what an entry is written, and by whom."""

    kind: str
    author: tuple[str, int | None]


class HelpDesk:
    def __init__(self, version: str = "1.18.5", path: Path | None = None) -> None:
        self.version = version
        #: Set by the bridge's settings.
        self.hold_field = False
        self.store = Store(path)
        with self.store.transaction():  # two processes may open a new file at the same time
            own = self.store.rows["setup"]
            if 1 not in own:
                # its own copy: a change must not reach another emulator
                directory = copy.deepcopy(DIRECTORY)
                own[1] = {"salt": secrets.token_hex(16), "directory": directory, "changes": 0}
                self.store.save("setup", 1)
        #: Mails that a real helpdesk would have sent: (address, text). Nothing leaves the process.
        self.sent: list[tuple[str, str]] = []

    @property
    def setup(self) -> Row:
        """Looked up each time: the store makes new objects when it reads its file again."""
        return self.store.rows["setup"][1]

    @property
    def directory(self) -> dict[str, list[Row]]:
        found: dict[str, list[Row]] = self.setup["directory"]
        return found

    def keyed(self, purpose: str, value: str) -> str:
        key = f"{self.setup['salt']}:{purpose}".encode()
        return hmac.new(key, value.encode(), hashlib.sha256).hexdigest()

    def department(self, name: str) -> int:
        """The id of a department; made if it is missing (seeding only)."""
        known = self.directory["departments"]
        for row in known:
            if row["name"].lower() == name.lower():
                return int(row["id"])
        number = max(int(row["id"]) for row in known) + 1
        access = [
            {**row, "department_ids": [*row["department_ids"], number]}
            if row["staff_id"] == BOT_STAFF_ID
            else row
            for row in self.directory["staff_access"]
        ]
        self.setup["directory"] = {
            **self.directory,
            "departments": [*known, {"id": number, "name": name, "parent_id": None}],
            "staff_access": access,
        }
        self.store.save("setup", 1)
        return number

    # ------------------------------------------------------------------ making objects
    def add_user(self, email: str, name: str, organization: str | None, run_id: str | None) -> int:
        for row in self.store.all("user"):
            if row["email"] == email:
                if organization is not None:
                    row["organization_id"] = self._organization(organization, run_id)
                    self.store.save("user", row["id"])
                return int(row["id"])
        user: Row = {"email": email, "name": name, "is_vip": None, "run_id": run_id}
        user["organization_id"] = self._organization(organization, run_id)
        return self.store.add("user", user)

    def _organization(self, name: str | None, run_id: str | None) -> int | None:
        if name is None:
            return None
        for row in self.store.all("organization"):
            if (row["name"], row["run_id"]) == (name, run_id):
                return int(row["id"])
        return self.store.add("organization", {"name": name, "run_id": run_id})

    def add_ticket(self, user_id: int, subject: str, created_at: str, **values: Any) -> int:
        row: Row = {
            "user_id": user_id,
            "subject": text.column(text.subject(subject, self.version)),
            "status_id": 1,
            "priority_id": 2,
            "department_id": 1,
            "topic_id": None,
            "sla_id": 1,
            "staff_id": None,
            "team_id": None,
            "due_at": None,
            "is_overdue": False,
            "source": "email",
            "on_hold": False,
            "locked_by": None,
            "collaborators": [],
            "custom_fields": {},
            "form_files": [],
            "related": [],
            "merged_into": None,
            #: What osTicket would refuse when closing: labels of the contract.
            "closing_refused": [],
            "created_at": created_at,
            "changed_at": created_at,
            "run_id": None,
            "key": None,
            **values,
        }
        number = self.store.add("ticket", row)
        row = self.store.rows["ticket"][number]
        row["number"] = f"{100_000 + number * 7}"
        self.add_event(row, "created", ("user", user_id), occurred_at=created_at)
        return number

    def add_file(self, file: SeedFile) -> int:
        try:
            base64.b64decode(file.content_base64, validate=True)
        except binascii.Error:
            raise ValueError("not base64") from None
        return self.store.add("attachment", {**file.model_dump()})

    def add_entry(self, ticket: Row, role: Role, body: str, **values: Any) -> Row:
        row: Row = {
            "ticket_id": ticket["id"],
            "kind": role.kind,
            "channel": ticket["source"],
            "author": list(role.author),
            "value": body,
            "format": "text",
            "created_at": stamp(now()),
            "auto_kind": None,
            "origin_ticket_id": None,
            "edited_at": None,
            "files": [],
            **values,
        }
        entry = self.store.rows["entry"][self.store.add("entry", row)]
        if role.kind != "internal_note":
            ticket["contact_at"] = max(last_contact(ticket), str(entry["created_at"]))
        self.touch(ticket, entry["created_at"])
        return entry

    def add_event(
        self, ticket: Row, name: str, author: tuple[str, int | None], **values: Any
    ) -> None:
        row = {"ticket_id": ticket["id"], "name": name, "author": list(author), "field": None}
        row |= {"old_value": None, "new_value": None, "occurred_at": stamp(now()), **values}
        self.store.add("event", row)
        self.touch(ticket, str(row["occurred_at"]))

    def set_status(self, ticket: Row, status_id: int, closer: int | None = None) -> None:
        """Closing takes the overdue mark and a due time that has passed away, and gives the
        ticket to ``closer``, also when it belonged to somebody else. A ticket that has the status
        already keeps everything."""
        if ticket["status_id"] == status_id:
            return
        ticket["status_id"] = status_id
        if self.state(ticket) != "closed":
            return
        ticket["is_overdue"] = False
        if ticket["due_at"] is not None and ticket["due_at"] <= stamp(now()):
            ticket["due_at"] = None
        if closer is not None:
            ticket["staff_id"] = closer

    def add_status_event(
        self, ticket: Row, was_closed: bool, author: tuple[str, int | None]
    ) -> None:
        """osTicket never records the old status, and for "reopened" not even the new one."""
        new = {"field": "status", "new_value": str(ticket["status_id"])}
        if self.state(ticket) == "closed":
            self.add_event(ticket, "closed", author, **new)
        elif was_closed:
            self.add_event(ticket, "reopened", author, field="status")
        else:
            self.add_event(ticket, "edited", author, **new)

    def touch(self, ticket: Row, moment: str) -> None:
        """Every change gets the next number: the emulator's sweeps go by it."""
        self.setup["changes"] += 1
        self.store.save("setup", 1)
        ticket["changed_at"] = max(ticket["changed_at"], moment)
        ticket["change"] = self.setup["changes"]
        self.store.save("ticket", ticket["id"])

    def customer_message(self, ticket: Row, body: str, user_id: int, **values: Any) -> Row:
        """A closed ticket is opened again, as osTicket does."""
        if self.state(ticket) == "closed":
            ticket["status_id"] = 1
            self.add_event(ticket, "reopened", ("user", user_id), field="status")
        return self.add_entry(ticket, Role("client", ("user", user_id)), body, **values)

    # ------------------------------------------------------------------ reading
    def state(self, ticket: Row) -> str:
        found = {row["id"]: row["state"] for row in self.directory["statuses"]}
        return str(found[ticket["status_id"]])

    def visible(self, ticket: Row) -> bool:
        """What the bot's staff account sees: tickets of its departments that are not deleted."""
        if self.state(ticket) == "deleted":
            return False
        access = self.directory["staff_access"]
        own = next(row for row in access if row["staff_id"] == BOT_STAFF_ID)
        found: bool = ticket["department_id"] in own["department_ids"]
        return found

    def visible_tickets(self) -> list[Row]:
        return [t for t in self.store.all("ticket") if self.visible(t)]

    def entries(self, ticket: Row) -> list[Row]:
        return [e for e in self.store.all("entry") if e["ticket_id"] == ticket["id"]]

    def events(self, ticket: Row) -> list[Row]:
        return [e for e in self.store.all("event") if e["ticket_id"] == ticket["id"]]

    def plain(self, entry: Row) -> str:
        """The text as a reader gets it, without the bridge's own mark."""
        value = text.plain(entry["value"], entry["format"])
        return text.MARK.sub("", value) if self.mark(entry) else value

    def mark(self, entry: Row) -> str | None:
        """Only the last line of a note by the bot counts, never a quoted one."""
        if entry["kind"] != "internal_note" or entry["author"] != ["staff", BOT_STAFF_ID]:
            return None
        found = text.MARK.search(text.plain(entry["value"], entry["format"]))
        return found.group(1) if found else None

    def _facts(self, ticket: Row) -> list[Any]:
        events = self.events(ticket)
        newest = events[-1]["id"] if events else 0
        # Without a hold field the bridge knows nothing about a hold.
        known = ticket if self.hold_field else ticket | {"on_hold": None}
        return [*(known[name] for name in _VERSION_FIELDS), ticket["subject"], newest]

    def version_token(self, ticket: Row) -> str:
        entries = self.entries(ticket)
        newest = entries[-1]["id"] if entries else 0
        value = json.dumps([*self._facts(ticket), newest])
        return f"v1-{hashlib.sha256(value.encode()).hexdigest()[:32]}"

    def addresses(self, ticket: Row) -> dict[str, str]:
        user = self.store.rows["user"][ticket["user_id"]]
        return {
            "recipient": f"{user['name']} <{user['email']}>",
            "sender": f"{SENDER[0]} <{self.setup.get('sender', SENDER[1])}>",
            "subject": f"Re: {ticket['subject']} [#{ticket['number']}]",
        }

    def other_entries(self, ticket: Row, own_notes: Collection[int]) -> list[int]:
        """The entries an approval covers: all except the bot's own notes that the caller names."""
        return [
            e["id"]
            for e in self.entries(ticket)
            if not (e["id"] in own_notes and self._is_own_note(e))
        ]

    def context_token(self, ticket: Row, own_notes: Collection[int]) -> str:
        others = self.other_entries(ticket, own_notes)
        value = json.dumps([*self._facts(ticket), others, self.addresses(ticket)])
        return f"c1-{self.keyed('context', value)[:32]}"

    @staticmethod
    def _is_own_note(entry: Row) -> bool:
        own: bool = entry["author"] == ["staff", BOT_STAFF_ID]
        return entry["kind"] == "internal_note" and own

    # ------------------------------------------------------------------ runs
    def objects_of(self, run_id: str) -> list[Made]:
        found: list[Made] = []
        tickets = [t for t in self.store.all("ticket") if t["run_id"] == run_id]
        found += [("ticket", t["id"], t["key"]) for t in tickets]
        for ticket in tickets:
            found += self._parts_of(ticket)
        for kind in ("user", "organization", "faq", "canned"):
            rows = [r for r in self.store.all(kind) if r.get("run_id") == run_id]
            found += [(kind, r["id"], r.get("key")) for r in rows]
        return found

    def _parts_of(self, ticket: Row) -> list[Made]:
        entries = self.entries(ticket)
        files = [f for e in entries for f in e["files"]]
        files += [f["attachment_id"] for f in ticket["form_files"]]
        parts = {
            "entry": [e["id"] for e in entries],
            "event": [e["id"] for e in self.events(ticket)],
            "attachment": files,
        }
        return [(kind, number, None) for kind, numbers in parts.items() for number in numbers]

    def delete_ticket(self, ticket: Row) -> None:
        for kind, number, _ in self._parts_of(ticket):
            self.store.delete(kind, number)
        self.store.delete("ticket", ticket["id"])

    def remove_run(self, run_id: str) -> int:
        found = self.objects_of(run_id)
        for kind, number, _ in found:
            self.store.delete(kind, number)
        return len(found)
