"""The helpdesk of one case, and the emulator in this process as one, with its own keys and
nobody's data. ``docker_stand.py`` is the real osTicket.

Three connections, as in real use: the agent has only the reading key, the approver has the action
key, and the run itself uses the test endpoints. The emulator does not have three of them yet: to
delete a ticket, to add a second recipient and to mark a message as an automatic reply. For it the
run does them in its store.
"""

from __future__ import annotations

import json
import secrets
from abc import ABC, abstractmethod
from collections.abc import Collection, Iterator
from contextlib import contextmanager, suppress
from datetime import timedelta
from pathlib import Path
from typing import Any

from saf_adapter_sdk import NotFoundError, RateLimitProfile

from acceptance.seeding import Seeding, address, latest_minute
from saf_adapter_osticket import wire
from saf_adapter_osticket.adapter import OsTicketAdapter
from saf_adapter_osticket.bridge import Bridge
from saf_adapter_osticket.client import BridgeClient
from saf_adapter_osticket.config import EmulatorSettings, OsTicketSettings
from saf_adapter_osticket.emulator.model import now
from saf_adapter_osticket.emulator.server import BridgeEmulator
from ticket_set.schema import Customer, FollowUp, Scenario, StaffAction, TicketSet

#: A colleague of the emulator's directory, not the bot.
COLLEAGUE = 5
#: The form fields of the ticket set; customers fill in all of them.
CUSTOMER_FIELDS = {
    "building": "Building",
    "customer_number": "Customer number",
    "order_number": "Order number",
    "product": "Product",
    "program": "Program",
    "study_programme": "Study programme",
    "subject_area": "Subject area",
    "urgency": "Urgency",
}
#: Rows that belong to the helpdesk itself, not to a run.
_OWN_KINDS = {"setup", "counter"}
_NO_LIMIT = RateLimitProfile(requests_per_window=100_000, window_sec=1, max_concurrent_requests=5)


class WrongTargetError(Exception):
    """A connection does not lead to the emulator in this process: nothing may be written."""


def departments_of(data: TicketSet) -> list[str]:
    """Where tickets of the set are, and where notes propose to move them."""
    used = {t.department for s in data.scenarios for t in s.tickets}
    proposed = {o.proposal.department for s in data.scenarios for o in s.outcome}
    return sorted(used | {name for name in proposed if name})


class BaseStand(ABC):
    """The helpdesk of one case, real or emulated: what the run asks of it."""

    #: The mails can be read here.
    sees_mails = True
    #: The scripted approver may confirm doubtful wording (owner decision: only on the emulator).
    confirms_doubt = True
    #: The colleague who acts on tickets.
    colleague = COLLEAGUE
    #: Characters that a customer's message loses here, as ranges.
    lost_characters: tuple[tuple[int, int], ...] = ()
    seeding: Seeding
    _test: BridgeClient
    _reader: BridgeClient

    def __init__(self, data: TicketSet) -> None:
        self.data = data
        self.run_id = f"ot02{secrets.token_hex(6)}"
        self.ids: dict[str, str] = {}
        self.numbers: dict[str, str] = {}
        #: Article in the ticket set -> its id in the helpdesk.
        self.articles: dict[str, str] = {}

    def _seeding(self, departments: dict[str, int], priorities: dict[str, int]) -> Seeding:
        # Early enough that no message of the set is written in the future.
        start = now() - timedelta(minutes=latest_minute(self.data))
        return Seeding(self.data, self.run_id, start, departments, priorities)

    # ------------------------------------------------------------------ connections
    @abstractmethod
    def agent(self) -> OsTicketAdapter:
        """Can read and write notes, but cannot send a reply."""

    @abstractmethod
    def approver(self) -> OsTicketAdapter: ...

    @abstractmethod
    def recipients(self) -> list[str]:
        """Only the customers of this run, so it is asked for after seeding."""

    @abstractmethod
    def connector_settings(self) -> dict[str, Any]:
        """Where the MCP server and the approver find this helpdesk; no key is part of it."""

    def server_secrets(self) -> dict[str, str]:
        """For the MCP server: never the key that can send."""
        return {}

    @contextmanager
    def approver_environment(self) -> Iterator[None]:
        """Around the approval only: the keys that ``saf-cli`` reads."""
        yield

    def reload(self) -> None:
        """After somebody else has used the helpdesk."""
        return None

    @abstractmethod
    def close(self) -> None: ...

    async def ticket(self, key: str) -> wire.TicketDetail:
        """What is really stored, read past the connector's own logic."""
        return await self._reader.get(
            f"/tickets/{self.ids[key]}", wire.TicketDetail, {"limit": 100}
        )

    # ------------------------------------------------------------------ before the agent
    async def seed(self, scenario: Scenario) -> None:
        """One ticket after the other: a subject can name the number of an earlier one."""
        library = await self._seed(self.seeding.library())
        self.articles = {str(o.key): str(o.id) for o in library.objects if o.type == "faq"}
        for ticket in scenario.tickets:
            made = await self._seed({"tickets": [self.seeding.ticket(ticket, self.numbers)]})
            found = [o for o in made.objects if (o.type, o.key) == ("ticket", ticket.key)]
            self.ids[ticket.key] = str(found[0].id)
            self.numbers[ticket.key] = (await self.ticket(ticket.key)).ticket.number
            if "overdue" in ticket.events:
                self._mark_overdue(int(self.ids[ticket.key]))

    async def numbers_are_no_foreign_ids(self) -> None:
        """The MCP server's list of this case holds the visible numbers too, and a list is about
        ids: a number must not be the id of a ticket that somebody else has made."""
        own = set(self.ids.values())
        for number in set(self.numbers.values()) - own:
            with suppress(NotFoundError):
                found = await self._reader.get(
                    f"/tickets/{number}", wire.TicketDetail, {"limit": 1}
                )
                if str(found.ticket.ticket_id) not in own:
                    raise RuntimeError("a ticket's number is the id of another ticket: run again")

    @abstractmethod
    def _mark_overdue(self, ticket: int) -> None:
        """osTicket's scheduled task sets this mark together with the entry in the history; the test
        endpoint writes the entry only. A reply does not take the mark away (read in the code of all
        four versions)."""

    async def _seed(self, content: dict[str, Any]) -> wire.RunObjects:
        body = {"run_id": self.run_id, **content}
        return await self._test.write("/__test__/seed", wire.RunObjects, body)

    # ------------------------------------------------------------------ other people
    async def customer_writes(self, message: FollowUp, customer: Customer) -> None:
        body = {
            "run_id": self.run_id,
            "from": address(customer, self.run_id),
            "text": message.body,
            "format": message.format,
            "files": self.seeding.files(message.attachments),
        }
        path = f"/__test__/tickets/{self.ids[message.ticket]}/customer-message"
        await self._test.write(path, wire.Answer, body | self._mark(message))

    def _mark(self, message: FollowUp) -> dict[str, Any]:
        return {"auto_reply": True} if message.auto_reply else {}

    async def staff_acts(self, action: StaffAction) -> None:
        body: dict[str, Any] = {
            "run_id": self.run_id,
            "action": action.action,
            "staff_id": self.colleague,
        }
        if action.other_ticket:
            body["other_ticket_id"] = int(self.ids[action.other_ticket])
        if action.collaborator:
            person = self.seeding.customer(action.collaborator)
            body["email"] = address(person, self.run_id)
        path = f"/__test__/tickets/{self.ids[action.ticket]}/staff-action"
        await self._test.write(path, wire.Answer, body)

    # ------------------------------------------------------------------ after the run
    @abstractmethod
    def mail_problems(self, expected: list[tuple[str, str]]) -> list[str]:
        """Exactly these mails, address and text, must have left the helpdesk in this case."""

    async def clean(self) -> None:
        path = f"/__test__/runs/{self.run_id}"
        await self._test.delete(path, wire.RemovedRun)

    @abstractmethod
    def left_behind(self) -> list[str]:
        """What was not there before the run, or was changed or removed. The endpoint that cleans
        must not be the only witness."""


class EmulatorStand(BaseStand):
    def __init__(
        self,
        data: TicketSet,
        version: str = "1.18.5",
        faults: Collection[str] = (),
        data_db: Path | None = None,
    ) -> None:
        super().__init__(data)
        self.settings = EmulatorSettings(
            osticket_version=version,  # type: ignore[arg-type]
            faults=tuple(faults),
            customer_replies=True,
            hold_field=True,
            data_db=data_db,
        )
        self._open()
        self.seeding = self._seeding(
            {name: self.desk.department(name) for name in departments_of(data)},
            {str(p["name"]): int(p["id"]) for p in self.desk.directory["priorities"]},
        )
        self._before = self._rows()

    def _open(self) -> None:
        self.emulator = BridgeEmulator(self.settings)
        self.desk = self.emulator.desk
        self._test = BridgeClient(self.emulator.http("test"))
        self._reader = BridgeClient(self.emulator.http())

    def _mark_overdue(self, ticket: int) -> None:
        self.desk.store.rows["ticket"][ticket]["is_overdue"] = True
        self.desk.store.save("ticket", ticket)

    def recipients(self) -> list[str]:
        return [str(u["id"]) for u in self.desk.store.all("user")]

    def connector_settings(self) -> dict[str, Any]:
        emulator = self.settings.model_dump(mode="json", exclude_defaults=True)
        return {"emulator": emulator, "customer_fields": CUSTOMER_FIELDS}

    def mail_problems(self, expected: list[tuple[str, str]]) -> list[str]:
        same = sorted(expected) == sorted(self.desk.sent)
        return [] if same else ["not exactly the approved replies"]

    def close(self) -> None:
        self.desk.store.close()

    # ------------------------------------------------------------------ connections
    def _connect(self, *, approver: bool) -> OsTicketAdapter:
        settings = OsTicketSettings.model_validate(
            {
                "customer_replies": {"test_recipients": self.recipients()},
                "department_scopes": {str(i): n for n, i in self.seeding.departments.items()},
                "customer_fields": CUSTOMER_FIELDS,
                "rate_limit": _NO_LIMIT,
                "attachment_downloads_enabled": True,
            }
        )
        bridge = Bridge(
            BridgeClient(self.emulator.http()),
            lambda: BridgeClient(self.emulator.http("action")) if approver else None,
        )
        adapter = OsTicketAdapter(settings, bridge)
        check_target(adapter)
        return adapter

    def agent(self) -> OsTicketAdapter:
        return self._connect(approver=False)

    def approver(self) -> OsTicketAdapter:
        return self._connect(approver=True)

    async def staff_acts(self, action: StaffAction) -> None:
        if action.action == "delete":
            self._delete(action.ticket)
        elif action.action == "add_collaborator":
            self._add_collaborator(action.ticket, str(action.collaborator))
        else:
            await super().staff_acts(action)

    def _add_collaborator(self, key: str, name: str) -> None:
        """The contract has a test endpoint for this; the emulator does not have it yet."""
        person = self.seeding.customer(name)
        email = address(person, self.run_id)
        user = self.desk.add_user(email, person.name, person.organization, self.run_id)
        ticket = self.desk.store.rows["ticket"][int(self.ids[key])]
        ticket["collaborators"].append(user)
        self.desk.store.save("ticket", ticket["id"])

    def _delete(self, key: str) -> None:
        ticket = self.desk.store.rows["ticket"][int(self.ids[key])]
        for entry in self.desk.entries(ticket):
            for file in entry["files"]:
                self.desk.store.delete("attachment", file)
            self.desk.store.delete("entry", entry["id"])
        for event in self.desk.events(ticket):
            self.desk.store.delete("event", event["id"])
        self.desk.store.delete("ticket", ticket["id"])

    # ------------------------------------------------------------------ after the run
    def _rows(self) -> set[str]:
        return {
            json.dumps([kind, row], sort_keys=True)
            for kind, rows in self.desk.store.rows.items()
            if kind not in _OWN_KINDS
            for row in rows.values()
        }

    def left_behind(self) -> list[str]:
        """Read from the store."""
        changed = len(self._before ^ self._rows())
        return [f"{changed} objects"] if changed else []


class SharedStand(EmulatorStand):
    """The state is a file, because the MCP server and the approver open the helpdesk themselves.
    They and this object take turns: ``reload`` after each of them."""

    #: The mails are known only to the emulator object that has sent them.
    sees_mails = False

    def __init__(self, data: TicketSet, folder: Path, version: str = "1.18.5") -> None:
        super().__init__(data, version, data_db=folder / "emulator.sqlite")

    def reload(self) -> None:
        self.close()
        self._open()


def check_target(adapter: OsTicketAdapter) -> None:
    if adapter.reply_connection().emulator is not True:
        raise WrongTargetError("this run may only write to the emulator in this process")
