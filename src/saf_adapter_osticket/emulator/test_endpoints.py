"""``/__test__/`` of the contract (section 9): seeding, acting as other people, cleaning a run."""

from __future__ import annotations

from typing import Any

from . import requests, text
from .model import HelpDesk, Role, now, stamp
from .state import Call, Refused
from .store import Row

Answer = tuple[int, dict[str, Any]]


class TestEndpoints:
    __test__ = False  # not a test class

    def __init__(self, desk: HelpDesk) -> None:
        self.desk = desk

    def _own(self, call: Call, run_id: str) -> Row:
        """Only a ticket of the run: a foreign one looks like a missing one."""
        ticket = self.desk.store.get("ticket", int(call.ids[0]))
        if ticket is None or ticket["run_id"] != run_id:
            raise Refused("NOT_FOUND")
        return ticket

    def seed(self, call: Call) -> Answer:
        asked: requests.Seed = call.body(requests.Seed)
        addresses = [t.customer.email for t in asked.tickets]
        if not all(a.endswith(f"@{asked.run_id}.example.test") for a in addresses):
            raise ValueError("an address of another run")
        for ticket in asked.tickets:
            self.add_ticket(ticket, asked.run_id)
        for article in asked.knowledge:
            row = {**article.model_dump(), "run_id": asked.run_id}
            row["category_id"] = 1 if article.visibility == "public" else 2
            row["answer"] = text.column(article.answer)
            row["question"] = f"[{asked.run_id}] {article.question}"
            self.desk.store.add("faq", row)
        for template in asked.templates:
            row = {**template.model_dump(), "department_id": None, "run_id": asked.run_id}
            row["body"] = text.column(template.body)
            row["title"] = f"[{asked.run_id}] {template.title}"
            self.desk.store.add("canned", row)
        return self._objects(asked.run_id)

    def _subject(self, seed: requests.SeedTicket) -> str:
        """osTicket stores a mail without a subject as ``[No Subject]``; "0" is none for it too.
        Every other way in needs a subject of which something is left."""
        nothing = ("", "0")
        if seed.source == "email" and seed.subject.strip() in nothing:
            return "[No Subject]"
        if text.subject(seed.subject, self.desk.version) in nothing:
            raise ValueError("subject")
        return seed.subject

    def add_ticket(self, seed: requests.SeedTicket, run_id: str | None) -> int:
        subject = self._subject(seed)
        customer = seed.customer
        user = self.desk.add_user(customer.email, customer.name, customer.organization, run_id)
        names = ("department_id", "topic_id", "priority_id", "status_id", "staff_id", "team_id")
        given = {n: v for n in names if (v := getattr(seed, n)) is not None}
        files = [
            {"attachment_id": self.desk.add_file(f), "field": field}
            for field, listed in seed.field_files.items()
            for f in listed
        ]
        number = self.desk.add_ticket(
            user,
            subject,
            seed.created_at,
            source=seed.source,
            due_at=seed.due_at,
            on_hold=seed.fields.get("on_hold") == "1",
            # The hold field has its own place in the bridge's answer.
            custom_fields={k: text.column(v) for k, v in seed.fields.items() if k != "on_hold"},
            form_files=files,
            run_id=run_id,
            key=seed.key,
            **given,
        )
        ticket = self.desk.store.rows["ticket"][number]
        for position, entry in enumerate(seed.entries):
            author = ("user", user) if entry.kind == "client" else ("staff", 5)
            # osTicket keeps the subject with the first message, also when it changes later.
            title = "" if position else ticket["subject"]
            self._entry(ticket, entry, Role(entry.kind, author), title)
        for event in seed.events:
            self.desk.add_event(ticket, event.name, ("staff", 5), occurred_at=event.occurred_at)
        return number

    def _entry(self, ticket: Row, given: requests.SeedEntry, role: Role, title: str) -> None:
        value = text.stored(given.body) if given.format == "text" else given.body
        files = [self.desk.add_file(f) for f in given.files]
        self.desk.add_entry(
            ticket,
            role,
            value,
            format=given.format,
            files=files,
            created_at=given.created_at,
            title=title,
        )

    def customer_message(self, call: Call) -> Answer:
        asked: requests.CustomerMessage = call.body(requests.CustomerMessage)
        ticket = self._own(call, asked.run_id)
        if not asked.from_.endswith(f"@{asked.run_id}.example.test"):
            raise ValueError("an address of another run")
        user = self.desk.add_user(asked.from_, "Test Customer", None, asked.run_id)
        value = text.stored(asked.text) if asked.format == "text" else asked.text
        files = [self.desk.add_file(f) for f in asked.files]
        entry = self.desk.customer_message(
            ticket,
            value,
            user,
            format=asked.format,
            files=files,
            channel="other",
            auto_kind=asked.auto_kind or ("auto_reply" if asked.auto_reply else None),
        )
        return 200, {"ok": True, "ticket_id": ticket["id"], "entry_id": entry["id"]}

    def staff_action(self, call: Call) -> Answer:
        asked: requests.StaffAction = call.body(requests.StaffAction)
        ticket = self._own(call, asked.run_id)
        actions = {
            "lock": self._lock,
            "unlock": self._lock,
            "assign": self._assign,
            "close": self._set_status,
            "reopen": self._set_status,
            "reply": self._staff_reply,
            "canned_reply": self._canned_reply,
            "edit_entry": self._edit,
            "add_collaborator": self._collaborator,
            "delete": self._delete,
        }
        entry_id = actions.get(asked.action, self._connect)(ticket, asked)
        return 200, {"ok": True, "ticket_id": ticket["id"], "entry_id": entry_id}

    def _lock(self, ticket: Row, asked: requests.StaffAction) -> None:
        ticket["locked_by"] = asked.staff_id if asked.action == "lock" else None
        self.desk.store.save("ticket", ticket["id"])

    def _assign(self, ticket: Row, asked: requests.StaffAction) -> None:
        ticket["staff_id"] = asked.staff_id
        assigned = {"field": "staff", "new_value": str(asked.staff_id)}
        self.desk.add_event(ticket, "assigned", ("staff", asked.staff_id), **assigned)

    def _set_status(self, ticket: Row, asked: requests.StaffAction) -> None:
        was_closed = self.desk.state(ticket) == "closed"
        self.desk.set_status(ticket, 3 if asked.action == "close" else 1, closer=asked.staff_id)
        self.desk.add_status_event(ticket, was_closed, ("staff", asked.staff_id))

    def _staff_reply(self, ticket: Row, asked: requests.StaffAction) -> int:
        role = Role("staff", ("staff", asked.staff_id))
        value = text.stored(asked.text or "")
        return int(self.desk.add_entry(ticket, role, value, channel="other")["id"])

    def _canned_reply(self, ticket: Row, asked: requests.StaffAction) -> int:
        """As a ticket filter does it; osTicket stores the colleague who opened the ticket."""
        template = self.desk.store.get("canned", asked.template_id or 0)
        if template is None:
            raise ValueError("template_id")
        role = Role("staff", ("staff", asked.staff_id))
        kind = {"auto_kind": "canned_response", "channel": "other"}
        return int(self.desk.add_entry(ticket, role, template["body"], **kind)["id"])

    def _edit(self, ticket: Row, asked: requests.StaffAction) -> int:
        """The edited entry gets a new id and keeps its time (E-09)."""
        old = self.desk.store.get("entry", asked.entry_id or 0)
        if old is None or old["ticket_id"] != ticket["id"]:
            raise Refused("NOT_FOUND")
        self.desk.store.delete("entry", old["id"])
        kept = {k: v for k, v in old.items() if k not in ("id", "ticket_id", "kind", "author")}
        kept |= {"value": text.stored(asked.text or ""), "edited_at": stamp(now())}
        role = Role(old["kind"], (old["author"][0], old["author"][1]))
        return int(self.desk.add_entry(ticket, role, kept.pop("value"), **kept)["id"])

    def _collaborator(self, ticket: Row, asked: requests.StaffAction) -> None:
        if asked.email is None or not asked.email.endswith(f"@{asked.run_id}.example.test"):
            raise ValueError("an address of another run")
        user = self.desk.add_user(asked.email, "Second Person", None, asked.run_id)
        ticket["collaborators"].append(user)
        self.desk.store.save("ticket", ticket["id"])

    def _delete(self, ticket: Row, _: requests.StaffAction) -> None:
        self._disconnect(ticket)
        self.desk.delete_ticket(ticket)

    def _connect(self, ticket: Row, asked: requests.StaffAction) -> None:
        """Link, or merge into the other ticket. A ticket has one parent: the last one."""
        other = self._other_ticket(ticket, asked)
        self._disconnect(ticket)
        merging = asked.action == "merge_into"
        there, back = ("merged_into", "merged_from") if merging else ("linked", "linked")
        ticket["related"].append({"ticket_id": other["id"], "relation": there})
        other["related"].append({"ticket_id": ticket["id"], "relation": back})
        if merging:
            self._merge(ticket, other)
            self.desk.set_status(ticket, 3, closer=asked.staff_id)
        for changed in (ticket, other):
            self.desk.add_event(changed, asked.action, ("staff", asked.staff_id))

    def _disconnect(self, ticket: Row) -> None:
        for old in ticket["related"]:
            parent = self.desk.store.rows["ticket"][old["ticket_id"]]
            kept = [r for r in parent["related"] if r["ticket_id"] != ticket["id"]]
            parent["related"] = kept
            self.desk.store.save("ticket", parent["id"])
        ticket["related"] = []

    def _other_ticket(self, ticket: Row, asked: requests.StaffAction) -> Row:
        other = self.desk.store.get("ticket", asked.other_ticket_id)
        if other is None or other["id"] == ticket["id"]:
            raise ValueError("other_ticket_id")
        if other["run_id"] != asked.run_id:
            raise ValueError("other_ticket_id")
        return other

    def _merge(self, ticket: Row, other: Row) -> None:
        """The entries move there (E-10)."""
        for entry in self.desk.entries(ticket):
            entry |= {"ticket_id": other["id"], "origin_ticket_id": ticket["id"]}
            self.desk.store.save("entry", entry["id"])
        ticket["merged_into"] = other["id"]
        if ticket["user_id"] != other["user_id"]:
            other["collaborators"].append(ticket["user_id"])

    def stored(self, call: Call) -> Answer:
        entry = self.desk.store.get("entry", int(call.ids[0]))
        if entry is None:
            raise Refused("NOT_FOUND")
        value = entry["value"]
        plain = entry["format"] == "text"
        return 200, {
            "ok": True,
            "entry_id": entry["id"],
            "value": value,
            "format": entry["format"],
            "shown_as": "html",
            "shown_value": text.shown(value) if plain else value,
        }

    def _objects(self, run_id: str) -> Answer:
        found = self.desk.objects_of(run_id)
        objects = [{"type": kind, "id": number, "key": key} for kind, number, key in found]
        return 200, {"ok": True, "run_id": run_id, "objects": objects}

    def run(self, call: Call) -> Answer:
        return self._objects(call.ids[0])

    def remove(self, call: Call) -> Answer:
        run_id = call.ids[0]
        removed = self.desk.remove_run(run_id)
        return 200, {"ok": True, "run_id": run_id, "removed": removed, "left": []}
