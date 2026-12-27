"""The tickets of the search questions as input of the bridge's test endpoint."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from saf_testkit.search_questions import Seed

from saf_adapter_osticket.emulator.model import now, stamp

#: osTicket has no status for who must answer.
OPEN, CLOSED = 1, 3
NORMAL, HIGH = 2, 3


@dataclass(frozen=True)
class Places:
    """Departments and staff of one helpdesk. ``staff``: owner of a seed -> id."""

    shown: int
    hidden: int
    staff: Mapping[str, int]


def ticket_of(seed: Seed, run: str, places: Places) -> dict[str, Any]:
    at = stamp(now() - timedelta(hours=seed.hours))
    entries = [{"kind": "client", "body": seed.body, "created_at": at}]
    if seed.replied is not None:
        replied = stamp(now() - timedelta(hours=seed.replied))
        entries.append({"kind": "staff", "body": "We look at it.", "created_at": replied})
    ticket: dict[str, Any] = {
        "key": seed.key,
        "subject": seed.subject,
        "customer": {
            "email": f"{seed.writer}@{run}.example.test",
            "name": f"Customer {seed.writer}",
            "organization": f"Company {seed.writer}",
        },
        "created_at": at,
        "entries": entries,
        "department_id": places.hidden if seed.hidden else places.shown,
        "priority_id": HIGH if seed.urgent else NORMAL,
        "status_id": CLOSED if seed.status == "closed" else OPEN,
    }
    owner = places.staff.get(seed.owner)
    return ticket if owner is None else ticket | {"staff_id": owner}
