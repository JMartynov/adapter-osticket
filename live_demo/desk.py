"""A real, unmodified osTicket in Docker as the helpdesk of the demo. Everything stays on this
computer: the ports are bound to 127.0.0.1 and the mail catcher keeps all mail."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, get_args

import yaml
from saf_adapter_sdk import NotFoundError
from saf_testkit.guided import app, cases, pictures, workspace
from saf_testkit.guided.desk import (
    COMMENT,
    MERGE,
    Background,
    Check,
    DemoError,
    Desk,
    Scene,
    Ticket,
)
from saf_testkit.guided.picture_scene import PICTURE, PICTURE_NAME
from saf_testkit.guided.tickets import TicketSet

from acceptance import docker_stand
from acceptance.claude_route import INTERNAL, POLICY
from acceptance.docker_stand import DockerHelpdesk, DockerStand, HelpdeskError
from live_demo import sets as ticket_sets
from live_demo.places import KEY, ROOT, STAND, STATE
from live_demo.scenes import COLLEAGUE, MESSAGES, OPEN, SCENES, Source
from saf_adapter_osticket import wire
from saf_adapter_osticket.config import OsTicketVersion
from saf_adapter_osticket.emulator.model import now, stamp
from ticket_set.loader import load
from ticket_set.schema import Scenario, StaffAction
from ticket_set.schema import Ticket as Written

#: The script of the Docker stands; it is no package, docker_stand.py loads it.
docker = docker_stand.docker  # type: ignore[attr-defined]
VERSIONS = get_args(OsTicketVersion)
#: The newest one, unless this variable names another that we support.
VERSION_SETTING = "OSTICKET_DEMO_VERSION"
VERSION = os.environ.get(VERSION_SETTING, VERSIONS[0])
TENANT = "demo"
#: Every customer of this osTicket is made up, also those who write later in the demo.
CUSTOMERS = [str(number) for number in range(1, 200)]


def _docker_check() -> Check:
    name = "Docker is running"
    if shutil.which("docker") is None:
        return Check(name, False, "'docker' was not found")
    asked = ["docker", "info", "--format", "{{.ServerVersion}}"]
    try:
        done = subprocess.run(asked, capture_output=True, timeout=30, check=False)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired):
        return Check(name, False, "it does not answer")
    return Check(name, done.returncode == 0, "start Docker Desktop and try again")


def _free_check() -> Check:
    name = f"no other osTicket {VERSION} is running"
    try:
        found = docker.existing(VERSION)
    except docker.StandError as error:
        return Check(name, False, str(error))
    return Check(name, not found, ", ".join(found))


def _bridge_check() -> Check:
    name = "the plugin osticket-ai-bridge is there"
    try:
        real = docker.bridge_path().name != "plugin-stub"
    except docker.StandError as error:
        return Check(name, False, str(error))
    return Check(name, real, "put the repository osticket-ai-bridge beside this one")


def _screenshot() -> dict[str, str]:
    content = base64.b64encode(PICTURE.read_bytes()).decode()
    return {"filename": PICTURE_NAME, "mime": "image/png", "content_base64": content}


class OsTicketDesk(Desk):
    system = "osTicket"
    about = "The help desk of a made-up company; its customers are made up, too."
    state = STATE

    def __init__(self) -> None:
        if VERSION not in VERSIONS:
            raise SystemExit(f"{VERSION_SETTING}: use one of {', '.join(VERSIONS)}")
        self.data = load()
        self.loop = Background()
        self._sources = MESSAGES | ticket_sets.sources(self.data)
        self.helpdesk = DockerHelpdesk(self.data, VERSION)
        self.stand: DockerStand | None = None
        self._known: dict[str, Ticket] = {}
        self._own = 0
        #: Message -> the key of its newest ticket, when a scene was shown again.
        self._shown: dict[str, str] = {}

    def scenes(self) -> Sequence[Scene]:
        return SCENES

    def sets(self) -> Sequence[TicketSet]:
        return ticket_sets.sets(self.data)

    def known(self) -> Mapping[str, Ticket]:
        return self._known

    def steering(self) -> Sequence[Path]:
        """The topics and risks. The other rules and tool texts are the core's own."""
        return [POLICY]

    # ------------------------------------------------------------------ start and end
    def before(self) -> list[Check]:
        found = _docker_check()
        return [found, _free_check(), _bridge_check()] if found.ok else [found]

    def start(self, *, unattended: bool) -> Any:
        STATE.mkdir(parents=True)
        run = {"version": VERSION, "run": self.helpdesk.one.run}
        (STATE / STAND).write_text(json.dumps(run), encoding="utf-8")
        print(f"osTicket {VERSION} starts in Docker. This takes one to two minutes.")
        try:
            self.helpdesk.start()
        except HelpdeskError as error:
            raise DemoError(str(error)) from error
        self._let_admin_see()
        self.stand = DockerStand(self.helpdesk)
        self.loop.run(self.stand._seed(self.stand.seeding.library()))
        for name, source in OPEN.items() if self.with_tour else ():
            self._known[name] = self._open(name, self._scenario(source.scenario).tickets[0])
        (STATE / KEY).write_text(str(self.helpdesk.reading), encoding="ascii")
        return self._write_config(unattended)

    def _let_admin_see(self) -> None:
        """osTicket shows also an administrator only the tickets of departments with access."""
        for number in self.helpdesk.departments.values():
            self.helpdesk.one.query(
                "INSERT INTO ost_staff_dept_access (staff_id, dept_id, role_id, flags)"  # noqa: S608
                f" SELECT staff_id, {number:d}, role_id, 1 FROM ost_staff"
                " WHERE username = 'standadmin'"
            )

    def _write_config(self, unattended: bool) -> Any:
        stand = self._stand()
        scopes = {str(i): name for name, i in stand.seeding.departments.items()}
        settings = {
            **stand.connector_settings(),
            "customer_replies": {"test_recipients": CUSTOMERS},
            "department_scopes": scopes,
            "attachment_downloads_enabled": True,
        }
        config = {
            "adapter": {"plugin": "osticket", "settings": settings},
            "core": {
                "policy_files": [POLICY.as_posix()],
                "kill_switch_file": "switch.yaml",
                "memory": {"enabled": True},
            },
            "mcp": {
                "tenant_id": TENANT,
                "acl_scopes": [*scopes.values(), INTERNAL],
                "staff_ref": f"staff_{stand.colleague}",
                "support_chat": {},
                "attachments": {"enabled": True, "closed_statuses": ["2", "3"]},
                "ticket_search": {"enabled": True},
            },
            "customer_replies": {
                "enabled": True,
                "test_targets_only": True,
                "database": (STATE / "replies.sqlite").as_posix(),
                "approver_file": (STATE / "approvers.json").as_posix(),
                "languages": ["en"],
                # Only in the acceptance test; with a person, only the person approves.
                "scripted_approver": {"enabled": unattended},
            },
            "picture_release": pictures.settings(STATE, unattended=unattended),
            "article_drafts": {"enabled": True},
            "human_cases": cases.settings(STATE),
        }
        switch = {"tenants": {TENANT: {"ai_enabled": True, "customer_replies_enabled": True}}}
        (STATE / "switch.yaml").write_text(yaml.safe_dump(switch), encoding="utf-8")
        path = STATE / "saf.yaml"
        path.write_text(yaml.safe_dump(config), encoding="utf-8")
        return path

    def server(self) -> dict[str, Any]:
        return app.server_entry("live_demo.server", ROOT)

    def unfinished(self) -> bool:
        return STATE.exists()

    def clean(self) -> list[str]:
        if not STATE.exists():
            return []
        try:
            run = json.loads((STATE / STAND).read_text(encoding="utf-8"))
        except FileNotFoundError:
            run = None
        left: list[str] = []
        if run:
            one = docker.Stand(run["version"], run=run["run"])
            one.down()
            left = one.leftovers()
        if not left:
            workspace.remove(STATE)
        return left + ([str(STATE)] if STATE.exists() else [])

    # ------------------------------------------------------------------ the customers
    def _stand(self) -> DockerStand:
        if self.stand is None:
            raise DemoError("osTicket is not running")
        return self.stand

    def _scenario(self, name: str) -> Scenario:
        return next(s for s in self.data.scenarios if s.id == name)

    def _open(
        self, name: str, written: Written, *, new: bool = True, files: Sequence[object] = ()
    ) -> Ticket:
        stand = self._stand()
        own = name.removesuffix(written.key)
        numbers = {k.removeprefix(own): n for k, n in stand.numbers.items() if k.startswith(own)}
        body = stand.seeding.ticket(written.model_copy(update={"key": name}), numbers)
        body["entries"][0]["files"] += files
        if new:
            body["created_at"] = body["entries"][0]["created_at"] = stamp(now())
        made = self.loop.run(stand._seed({"tickets": [body]}))
        stand.ids[name] = next(
            str(o.id) for o in made.objects if (o.type, o.key) == ("ticket", name)
        )
        detail = self.loop.run(stand.ticket(name))
        stand.numbers[name] = detail.ticket.number
        customer = stand.seeding.customer(written.customer)
        return Ticket(
            stand.ids[name], detail.ticket.number, body["subject"], customer.name, written.body
        )

    def send(self, name: str) -> Ticket:
        source = self._sources[name]
        if source.follow_up:
            return self._follow_up(source)
        scenario = self._scenario(source.scenario)
        written = scenario.tickets[source.number]
        fields = {**written.fields, **source.fields}
        written = written.model_copy(update={"fields": fields, **source.words})
        if not source.whole:
            files = [_screenshot()] if source.picture else []
            return self._open(self._free(name), written, files=files)
        return self._whole(name, scenario, written)

    def _whole(self, name: str, scenario: Scenario, written: Written) -> Ticket:
        """With its history; with its last ticket comes what colleagues did before."""
        ticket = self._open(name, written, new=not written.thread)
        if "overdue" in written.events:
            self._stand()._mark_overdue(int(ticket.id))
        if written.key == scenario.tickets[-1].key:
            for action in scenario.staff_actions:
                if action.at == "start":
                    self._staff(scenario, action)
        return ticket

    def _staff(self, scenario: Scenario, action: StaffAction) -> None:
        other = action.other_ticket
        keys = {
            "ticket": ticket_sets.message(scenario, action.ticket),
            "other_ticket": ticket_sets.message(scenario, other) if other else None,
        }
        self.loop.run(self._stand().staff_acts(action.model_copy(update=keys)))

    def _free(self, name: str) -> str:
        """A scene can be shown twice."""
        if name not in self._stand().ids:
            return name
        self._own += 1
        self._shown[name] = f"{name}_{self._own}"
        return self._shown[name]

    def _newest(self, name: str) -> str:
        return self._shown.get(name, name)

    def _follow_up(self, source: Source) -> Ticket:
        """The newest ticket of that message: a scene can be shown twice."""
        stand = self._stand()
        scenario = self._scenario(source.scenario)
        key = self._newest(source.ticket)
        found = next(f for f in scenario.follow_ups if f.id == source.follow_up)
        message = found.model_copy(update={"ticket": key})
        customer = stand.seeding.customer(scenario.tickets[0].customer)
        self.loop.run(stand.customer_writes(message, customer))
        subject = scenario.tickets[0].subject
        return Ticket(stand.ids[key], stand.numbers[key], subject, customer.name, found.body)

    def own_message(self, text: str, subject: str = "") -> Ticket:
        first = self._scenario("it_vpn_after_password_change").tickets[0]
        self._own += 1
        plain = {"subject": subject or text[:60], "body": text, "attachments": []}
        return self._open(f"own_{self._own}", first.model_copy(update=plain))

    def happens(self, event: str, ticket: Ticket | None) -> None:
        if event.startswith(ticket_sets.STAFF) and ticket is not None:
            key = next(k for k, number in self._stand().ids.items() if number == ticket.id)
            action = {"ticket": "t1", "at": "start", "action": event[len(ticket_sets.STAFF) :]}
            acts = StaffAction.model_validate(action).model_copy(update={"ticket": key})
            self.loop.run(self._stand().staff_acts(acts))
            return
        if event.startswith(MERGE) and ticket is not None:
            self._merge(ticket, self._newest(event[len(MERGE) :]))
            return
        if event == COMMENT and ticket is not None:
            self._comment(int(ticket.id))
            return
        if event != "hold" or ticket is None:
            super().happens(event, ticket)
            return
        self.helpdesk.one.query(
            "UPDATE ost_form_entry_values v JOIN ost_form_entry e ON e.id = v.entry_id"  # noqa: S608
            " JOIN ost_form_field f ON f.id = v.field_id SET v.value = '1'"
            " WHERE f.name = 'on_hold' AND e.object_type = 'T'"
            f" AND e.object_id = {int(ticket.id):d}"
        )

    def _merge(self, ticket: Ticket, into: str) -> None:
        key = next(k for k, number in self._stand().ids.items() if number == ticket.id)
        given = {"ticket": "t1", "at": "start", "action": "merge_into", "other_ticket": "t2"}
        action = StaffAction.model_validate(given)
        keys = {"ticket": key, "other_ticket": into}
        self.loop.run(self._stand().staff_acts(action.model_copy(update=keys)))

    def _comment(self, ticket: int) -> None:
        """An internal note of the colleague, as osTicket stores it."""
        self.helpdesk.one.query(
            "INSERT INTO ost_thread_entry"  # noqa: S608
            " (thread_id, staff_id, type, poster, title, body, format, created, updated)"
            f" SELECT h.id, s.staff_id, 'N', s.username, '', '{COLLEAGUE}', 'text', NOW(), NOW()"
            " FROM ost_thread h JOIN ost_staff s"
            f" WHERE h.object_type = 'T' AND h.object_id = {ticket:d}"
            f" AND s.staff_id = {int(self._stand().colleague):d}"
        )

    # ------------------------------------------------------------------ what is there now
    def _entries(self, ticket_id: str, kind: str) -> list[str]:
        stand = self._stand()
        path = f"/tickets/{ticket_id}"
        try:
            found = self.loop.run(stand._reader.get(path, wire.TicketDetail, {"limit": 100}))
        except NotFoundError:
            return []  # a colleague has deleted it
        return [e.body for e in found.entries if e.is_bot and e.kind == kind]

    def replies(self, ticket_id: str) -> list[str]:
        return self._entries(ticket_id, "staff")

    def notes(self, ticket_id: str) -> list[str]:
        return self._entries(ticket_id, "internal_note")

    def pages(self) -> Mapping[str, str]:
        site = self.helpdesk.one
        return {
            "osTicket for staff": f"{site.web_url}/scp/",
            "Mails that customers get": site.mail_url,
        }

    def links(self, ticket: Ticket) -> Mapping[str, str]:
        site = self.helpdesk.one
        return {
            "ticket in osTicket": f"{site.web_url}/scp/tickets.php?id={ticket.id}",
            "mails to customers": site.mail_url,
        }

    def page_notes(self) -> str:
        env = self.helpdesk.one.write_env()
        name, word = env["OST_ADMIN_USER"], env["OST_ADMIN_PASSWORD"]
        return f"  Sign in to osTicket: {name} / {word}  (made for this demo, deleted with it)"

    @contextmanager
    def approving(self) -> Iterator[None]:
        with self._stand().approver_environment():
            yield
