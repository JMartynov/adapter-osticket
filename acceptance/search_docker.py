"""The search questions on a real, unmodified osTicket in Docker (OT-06). It is started for this run
and removed afterwards. What it holds is read from its database, past the plugin."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import yaml
from saf_testkit.search_questions import TICKETS, Desk, Stored

from acceptance.claude_route import POLICY
from acceptance.docker_stand import DockerHelpdesk
from acceptance.search_seeds import Places, ticket_of
from acceptance.work_folder import work_folder
from saf_adapter_osticket import wire
from saf_adapter_osticket.config import READING_KEY_ENV
from ticket_set.loader import load

RUN = "search01"
#: The administrator of the stand, for the engineer another member of staff.
ADMINISTRATOR = 1


async def _seed(helpdesk: DockerHelpdesk, places: Places) -> dict[str, int]:
    body = {"run_id": RUN, "tickets": [ticket_of(t, RUN, places) for t in TICKETS]}
    client = helpdesk.client(helpdesk.test_key)
    try:
        made = await client.write("/__test__/seed", wire.RunObjects, body)
    finally:
        await client.aclose()
    return {str(o.key): o.id for o in made.objects if o.type == "ticket"}


def _give_to_colleague(helpdesk: DockerHelpdesk, ids: dict[str, int]) -> None:
    """The test endpoint accepts only its own staff."""
    for ticket in TICKETS:
        if ticket.owner == "colleague":
            helpdesk.one.query(
                f"UPDATE ost_ticket SET staff_id = {ADMINISTRATOR}"  # noqa: S608 - own numbers
                f" WHERE ticket_id = {ids[ticket.key]:d}"
            )


def _stored(helpdesk: DockerHelpdesk, ids: dict[str, int]) -> dict[str, Stored]:
    rows = helpdesk.one.query(
        "SELECT t.ticket_id, t.number, s.name, s.state FROM ost_ticket t"
        " JOIN ost_ticket_status s ON s.id = t.status_id"
    )
    found = {int(row[0]): row[1:] for row in rows}
    stored = {}
    for ticket in TICKETS:
        number, status, state = found[ids[ticket.key]]
        ticket_id = str(ids[ticket.key])
        stored[ticket.key] = Stored(ticket_id, status, state == "open", -ticket.changed, number)
    return stored


def _config(folder: Path, helpdesk: DockerHelpdesk, scopes: dict[str, str]) -> Path:
    settings = helpdesk.settings(installation_id=helpdesk.installation, department_scopes=scopes)
    config: dict[str, Any] = {
        "adapter": {"plugin": "osticket", "settings": settings},
        "core": {"policy_files": [POLICY.as_posix()]},
        "mcp": {
            "tenant_id": "acceptance",
            "acl_scopes": ["support"],
            "staff_ref": str(helpdesk.colleague),
            "ticket_search": {"enabled": True},
        },
    }
    path = folder / "saf.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path


@contextmanager
def open_docker_desk(version: str) -> Iterator[Desk]:
    helpdesk = DockerHelpdesk(load(), version)
    helpdesk.start()
    try:
        shown, hidden = list(helpdesk.departments.values())[:2]
        staff = {"me": helpdesk.colleague}
        ids = asyncio.run(_seed(helpdesk, Places(shown, hidden, staff)))
        _give_to_colleague(helpdesk, ids)
        tickets = _stored(helpdesk, ids)
        unknown = str(max(int(str(t.number)) for t in tickets.values()) + 5000)
        with work_folder() as folder:
            config = _config(folder, helpdesk, {str(shown): "support", str(hidden): "sales"})
            secrets = {READING_KEY_ENV: helpdesk.reading}
            yield Desk(f"osTicket {version}", config, tickets, unknown, helpdesk.tables, secrets)
    finally:
        helpdesk.close()
