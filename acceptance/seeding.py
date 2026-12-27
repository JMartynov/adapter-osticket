"""A scenario of the ticket set as input of the bridge's test endpoints."""

from __future__ import annotations

import base64
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from saf_adapter_osticket.emulator.model import stamp
from ticket_set.loader import content_of, with_numbers
from ticket_set.schema import Customer, Entry, Message, Ticket, TicketSet

_KINDS = {"customer": "client", "staff": "staff", "note": "internal_note"}


def address(customer: Customer, run_id: str) -> str:
    """The test endpoints accept only addresses of the run."""
    return f"{customer.email.split('@')[0]}@{run_id}.example.test"


def latest_minute(data: TicketSet) -> int:
    """When the last message of the set is written, in minutes after the start."""
    tickets = [ticket for scenario in data.scenarios for ticket in scenario.tickets]
    times = [ticket.at_min for ticket in tickets]
    return max(times + [entry.at_min for ticket in tickets for entry in ticket.thread])


@dataclass(frozen=True)
class Seeding:
    """``departments`` and ``priorities``: name in the ticket set -> id in the helpdesk."""

    data: TicketSet
    run_id: str
    start: datetime
    departments: Mapping[str, int]
    priorities: Mapping[str, int]

    def at(self, minutes: int) -> str:
        return stamp(self.start + timedelta(minutes=minutes))

    def customer(self, name: str) -> Customer:
        return next(c for c in self.data.customers if c.id == name)

    def files(self, names: Iterable[str]) -> list[dict[str, str]]:
        known = {a.id: a for a in self.data.attachments}
        return [
            {
                "filename": known[name].shown_as,
                "mime": "text/plain",
                "content_base64": base64.b64encode(content_of(known[name]).encode()).decode(),
            }
            for name in names
        ]

    def _entry(self, message: Message, kind: str, minutes: int) -> dict[str, Any]:
        return {
            "kind": kind,
            "body": message.body,
            "format": message.format,
            "created_at": self.at(minutes),
            "files": self.files(message.attachments),
        }

    def _entries(self, ticket: Ticket) -> list[dict[str, Any]]:
        thread: list[Entry] = sorted(ticket.thread, key=lambda e: e.at_min)
        opening = self._entry(ticket, "client", ticket.at_min)
        return [opening, *(self._entry(e, _KINDS[e.by], e.at_min) for e in thread)]

    def ticket(self, ticket: Ticket, numbers: Mapping[str, str]) -> dict[str, Any]:
        """``numbers``: visible numbers of the tickets that were made before."""
        customer = self.customer(ticket.customer)
        return {
            "key": ticket.key,
            "subject": with_numbers(ticket.subject, dict(numbers)),
            "customer": {
                "email": address(customer, self.run_id),
                "name": customer.name,
                "organization": customer.organization,
            },
            "created_at": self.at(ticket.at_min),
            "entries": self._entries(ticket),
            "department_id": self.departments[ticket.department],
            "priority_id": self.priorities[ticket.priority],
            "due_at": None if ticket.due_min is None else self.at(ticket.due_min),
            "source": ticket.channel,
            "fields": ticket.fields,
            "events": [
                {"name": name, "occurred_at": self.at(minutes)}
                for name, minutes in sorted(ticket.events.items(), key=lambda e: e[1])
            ],
        }

    def library(self) -> dict[str, Any]:
        """All articles and canned responses, so that the agent has to find the right one."""
        return {
            "knowledge": [
                {
                    "key": a.id,
                    "question": a.question,
                    "answer": a.answer,
                    "visibility": a.visibility,
                    "updated_at": stamp(self.start - timedelta(days=a.updated_days_ago)),
                }
                for a in self.data.articles
            ],
            "templates": [
                {"key": c.id, "title": c.title, "body": c.body, "updated_at": stamp(self.start)}
                for c in self.data.canned_responses
            ],
        }
