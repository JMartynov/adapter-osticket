"""``uv run python -m acceptance.search_questions --out FOLDER``: the questions of an
engineer about finding tickets, on the osTicket emulator (``saf_testkit.search_questions``). With
``--docker VERSION`` as first argument on a real osTicket in Docker."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, get_args

import saf_core
import yaml
from saf_testkit.search_questions import TICKETS, Desk, Seed, Stored
from saf_testkit.search_run import Helpdesk, main

from acceptance.claude_route import POLICY
from acceptance.search_docker import open_docker_desk
from acceptance.search_seeds import Places, ticket_of
from acceptance.work_folder import work_folder
from saf_adapter_osticket.config import EmulatorSettings, OsTicketVersion
from saf_adapter_osticket.emulator.model import last_contact
from saf_adapter_osticket.emulator.requests import SeedTicket
from saf_adapter_osticket.emulator.server import BridgeEmulator
from saf_adapter_osticket.emulator.test_endpoints import TestEndpoints

ROOT = Path(__file__).resolve().parents[1]
RUN = "search01"
VERSIONS = get_args(OsTicketVersion)
SUPPORT, SALES = 1, 2
STAFF = {"me": 5, "colleague": 6}
PLACES = Places(SUPPORT, SALES, STAFF)


def _seed(seed: Seed) -> SeedTicket:
    return SeedTicket.model_validate(ticket_of(seed, RUN, PLACES))


def _stored(emulator: BridgeEmulator, ticket_id: int) -> Stored:
    desk = emulator.desk
    row = desk.store.rows["ticket"][ticket_id]
    names = {s["id"]: str(s["name"]) for s in desk.directory["statuses"]}
    changed = datetime.fromisoformat(last_contact(row)).timestamp()
    status, number = names[row["status_id"]], str(row["number"])
    return Stored(str(ticket_id), status, desk.state(row) == "open", changed, number)


def _config(folder: Path, settings: EmulatorSettings) -> Path:
    emulator = settings.model_dump(mode="json", exclude_defaults=True)
    scopes = {str(SUPPORT): "support", str(SALES): "sales"}
    config: dict[str, Any] = {
        "adapter": {
            "plugin": "osticket",
            "settings": {"department_scopes": scopes, "emulator": emulator},
        },
        "core": {"policy_files": [POLICY.as_posix()]},
        "mcp": {
            "tenant_id": "acceptance",
            "acl_scopes": ["support"],
            "staff_ref": str(STAFF["me"]),
            "ticket_search": {"enabled": True},
        },
    }
    path = folder / "saf.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path


@contextmanager
def open_desk() -> Iterator[Desk]:
    with work_folder() as folder:
        settings = EmulatorSettings(data_db=folder / "emulator.sqlite")
        emulator = BridgeEmulator(settings)
        endpoints = TestEndpoints(emulator.desk)
        ids = {t.key: endpoints.add_ticket(_seed(t), RUN) for t in TICKETS}
        tickets = {key: _stored(emulator, number) for key, number in ids.items()}
        emulator.desk.store.close()

        def snapshot() -> object:
            """Read again from the file: the MCP server has its own emulator on it."""
            store = BridgeEmulator(settings).desk.store
            rows = {kind: dict(rows) for kind, rows in store.rows.items()}
            store.close()
            return rows

        unknown = str(max(int(str(t.number)) for t in tickets.values()) + 5000)
        yield Desk("osTicket", _config(folder, settings), tickets, unknown, snapshot)


REPOS = {"adapter-osticket": ROOT, "support-agent-core": Path(saf_core.__file__).parent}
HELPDESK = Helpdesk("osTicket emulator", REPOS, open_desk)


def real_helpdesk(version: str) -> Helpdesk:
    return Helpdesk(f"osTicket {version} in Docker", REPOS, partial(open_docker_desk, version))


def run_main(arguments: list[str]) -> int:
    if arguments[:1] != ["--docker"]:
        return main(HELPDESK, arguments)
    if arguments[1:2] == [] or arguments[1] not in VERSIONS:
        print(f"--docker needs one of {', '.join(VERSIONS)}", file=sys.stderr)
        return 2
    return main(real_helpdesk(arguments[1]), arguments[2:])


if __name__ == "__main__":
    sys.exit(run_main(sys.argv[1:]))
