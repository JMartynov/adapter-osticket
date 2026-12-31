"""A real osTicket in Docker as the helpdesk of a run: unmodified, with the plugin.

``DockerHelpdesk`` is one started stand for the whole run, ``DockerStand`` the part of one case on
it. Everything stays on this computer: the ports are bound to 127.0.0.1 and Mailpit catches all
mail. The connector never reads the database; the run does, as a witness from outside.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import os
import re
import secrets
import sys
import unicodedata
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

from acceptance.stand import CUSTOMER_FIELDS, BaseStand, WrongTargetError, departments_of
from saf_adapter_osticket import wire
from saf_adapter_osticket.adapter import OsTicketAdapter, create_adapter, live_http
from saf_adapter_osticket.client import BridgeClient
from saf_adapter_osticket.config import ACTION_KEY_ENV, READING_KEY_ENV, OsTicketSettings
from ticket_set.schema import Scenario, TicketSet

sys.path.append(str(Path(__file__).resolve().parents[1] / "docker"))
import stand as docker  # noqa: E402 - the script of the stands, which is no package

bridge_path = docker.bridge_path
SETUP = "/var/www/html/include/plugins/ai-bridge/dev-only/stand_setup.php"
_NAME = re.compile(r"[a-z][a-z0-9_]{1,40}")
#: osTicket's own notes about its work. [proposed]: to be confirmed on each version. The copies of
#: contact data (``ost_user__cdata``) keep a row of each deleted customer: 41 after a run on 1.18.5.
_TECHNICAL = re.compile(
    r"ost_(session|syslog|sequence|_search|config|lock|draft|(user|organization|task)__cdata)"
)
_LIVE = (
    "SELECT t.id FROM ost_thread t LEFT JOIN ost_ticket k ON k.ticket_id = t.object_id"
    " WHERE t.object_type NOT IN ('T', 'C') OR k.ticket_id IS NOT NULL"
)
#: osTicket keeps something of a deleted ticket: its history, the message ids of its mails
#: (class.thread.php only empties the headers), and after a merge the empty thread of the merged
#: ticket (seen on 1.18.5). Only what belongs to an existing ticket is compared here.
_WITH_REMAINS = {
    "ost_thread": f"id IN ({_LIVE})",
    "ost_thread_event": f"thread_id IN ({_LIVE})",
    "ost_thread_referral": f"thread_id IN ({_LIVE})",
    "ost_thread_entry_email": "thread_entry_id IN (SELECT id FROM ost_thread_entry)",
    "ost_thread_entry_merge": "thread_entry_id IN (SELECT id FROM ost_thread_entry)",
}
#: Type of the form -> the table with a copy of its answers.
_COPIES = {"T": "ost_ticket__cdata", "U": "ost_user__cdata", "O": "ost_organization__cdata"}
_RATE = {"requests_per_window": 10_000, "window_sec": 1, "max_concurrent_requests": 3}


class HelpdeskError(Exception):
    """There is no stand for this run."""


def _own_stand(version: str) -> docker.Stand:
    """With its own Docker project. The ports are fixed, so of two stands of a version the second
    cannot start, and what it removes is its own."""
    try:
        return docker.Stand(version, run=secrets.token_hex(4))
    except docker.StandError as error:
        raise HelpdeskError(str(error)) from error


def _is_a_sign(character: str) -> bool:
    """What osTicket may lose: emoji and signs, never a letter or anything of ASCII."""
    letter = unicodedata.category(character).startswith("L") and character not in "ªº"
    return not (character.isascii() or letter)


def _signs(ranges: Iterable[Sequence[str]]) -> tuple[tuple[int, int], ...]:
    """The ranges of the health report. A wrong one would hide lost words from every comparison."""
    found = tuple((int(a[2:], 16), int(b[2:], 16)) for a, b in ranges)
    for first, last in found:
        if not all(_is_a_sign(chr(n)) for n in range(first, min(last, 0xFFFF) + 1)):
            raise WrongTargetError("the health report calls ordinary letters unstorable")
    return found


def _names(names: Iterable[str]) -> list[str]:
    """They become part of an SQL text."""
    found = sorted(set(names))
    wrong = [name for name in found if not _NAME.fullmatch(name)]
    if wrong:
        raise ValueError(f"not a plain name: {wrong}")
    return found


def fields_of(data: TicketSet) -> list[str]:
    return _names(f for s in data.scenarios for t in s.tickets for f in t.fields)


class DockerHelpdesk:
    def __init__(self, data: TicketSet, version: str, one: docker.Stand | None = None) -> None:
        self.data = data
        self.one = one or _own_stand(version)
        self.reading = docker.Secret(secrets.token_hex(32))
        self.action = docker.Secret(secrets.token_hex(32))
        self.test_key = docker.Secret()
        self.installation = ""
        self.lost_characters: tuple[tuple[int, int], ...] = ()
        self.colleague = 0
        self.departments: dict[str, int] = {}
        self.priorities: dict[str, int] = {}

    def start(self) -> None:
        self._refuse_another()
        try:
            self.one.up()
            self._prepare()
        except BaseException as error:  # also Ctrl+C: nothing may stay behind
            self.close()
            if not isinstance(error, Exception):
                raise
            raise HelpdeskError(f"the stand did not start: {type(error).__name__}") from error

    def _refuse_another(self) -> None:
        """Perhaps somebody else's: it is neither used nor removed."""
        version = self.one.version
        try:
            found = docker.existing(version)
        except docker.StandError as error:
            raise HelpdeskError(str(error)) from error
        if found:
            raise HelpdeskError(
                f"a stand for {version} exists already ({', '.join(found)}). If nobody uses it:"
                f" python docker/stand.py down {version} --runs"
            )

    def close(self) -> None:
        """Docker finds what to remove by the label with the project, so by the id of this run."""
        if not self.one.run:
            raise HelpdeskError("only a stand of this run is removed, and this one has no run id")
        try:
            self.one.down()
        except docker.StandError as error:
            raise HelpdeskError(
                "the stand could not be removed: python docker/stand.py down"
                f" {self.one.version} --runs"
            ) from error

    # ------------------------------------------------------------------ setting up
    def _prepare(self) -> None:
        self.test_key = docker.Secret(self.one.write_env()["OST_BRIDGE_TEST_KEY"])
        ids = self._setup()
        self.colleague = int(ids["agent"])
        for name in fields_of(self.data):
            self._add_field(name)
        self._complete_copies()
        for name in _names(departments_of(self.data)):
            self.departments[name] = self._add_department(name, ids)
        found = self.one.query("SELECT priority, priority_id FROM ost_ticket_priority")
        self.priorities = {name: int(number) for name, number in found}
        health = asyncio.run(self._checked())
        self.installation = health.installation_id
        self.lost_characters = _signs(health.capabilities.unstorable_characters)

    def _setup(self) -> dict[str, Any]:
        """Through osTicket's own form, as an administrator would."""
        settings = {
            "reading_key": self.reading,
            "action_key": self.action,
            "allowed_ips": self.one.host_address(),
            "require_https": False,
            "custom_fields": ", ".join(fields_of(self.data)),
            "max_attachment_mb": "1",
            "customer_replies": True,
            "hold_field": "on_hold",
        }
        text = docker.Secret(json.dumps({"settings": settings}))
        script = 'exec php "$1" "$(cat)"'
        out = self.one.exec("osticket", "sh", "-c", script, "sh", SETUP, stdin=text)
        result: dict[str, Any] = json.loads(out.splitlines()[-1])
        if not result["settings"]["saved"]:  # its other values are the keys
            raise RuntimeError("the settings of the plugin were not saved")
        return result

    def _add_field(self, name: str) -> None:
        """A field of the ticket form like the one that the stand has already."""
        self.one.query(
            "INSERT INTO ost_form_field (form_id, type, label, name, sort, flags, created, updated)"  # noqa: S608
            f" SELECT form_id, type, '{name}', '{name}', sort, flags, NOW(), NOW()"
            " FROM ost_form_field WHERE name = 'product_version'"
        )

    def _complete_copies(self) -> None:
        """osTicket keeps the answers of a form also in a table with a column for each field, which
        its own editor of fields makes anew. After fields added by SQL a column is missing, and
        1.16.6 mails that database error to the administrator. The column of a field without a
        name is called ``field_<id>``."""
        fields = self.one.query(
            "SELECT f.type, IF(d.name <> '', d.name, CONCAT('field_', d.id))"
            " FROM ost_form f JOIN ost_form_field d ON d.form_id = f.id"
            " WHERE f.type IN ('T', 'U', 'O')"
        )
        for form, table in _COPIES.items():
            names = [name for kind, name in fields if kind == form and name.isidentifier()]
            columns = ", ".join(f"ADD COLUMN IF NOT EXISTS `{name}` LONGTEXT" for name in names)
            if columns:
                self.one.query(f"ALTER TABLE IF EXISTS {table} {columns}")

    def _add_department(self, name: str, ids: dict[str, Any]) -> int:
        """Open to the bot and to the colleague, each with the role of its own department."""
        known, bot, colleague = (int(ids[key]) for key in ("open_department", "bot", "agent"))
        self.one.query(
            "INSERT INTO ost_department (name, flags, signature, ispublic, created, updated)"  # noqa: S608
            f" SELECT '{name}', flags, '', ispublic, NOW(), NOW()"
            f" FROM ost_department WHERE id = {known}"
        )
        number = int(self.one.query(f"SELECT id FROM ost_department WHERE name = '{name}'")[0][0])  # noqa: S608
        self.one.query(f"UPDATE ost_department SET path = '/{number}/' WHERE id = {number}")  # noqa: S608
        self.one.query(
            "INSERT INTO ost_staff_dept_access (staff_id, dept_id, role_id, flags)"  # noqa: S608
            f" SELECT staff_id, {number}, role_id, 1 FROM ost_staff"
            f" WHERE staff_id IN ({bot}, {colleague})"
        )
        return number

    # ------------------------------------------------------------------ connections
    def settings(self, **more: Any) -> dict[str, Any]:
        url = f"{self.one.web_url}/api/ai-bridge/v1"
        return {"mode": "live", "bridge_url": url, "rate_limit": _RATE, **more}

    def client(self, key: str) -> BridgeClient:
        return BridgeClient(live_http(OsTicketSettings.model_validate(self.settings()), key))

    async def _checked(self) -> wire.Health:
        """The run writes only to a test system of the wanted version."""
        client = self.client(self.reading)
        health = await client.get("/health", wire.Health)
        await client.aclose()
        if not health.test_mode or health.osticket_version != self.one.version:
            raise WrongTargetError("not the test stand that was started")
        return health

    # ------------------------------------------------------------------ witnesses
    def tables(self) -> dict[str, str]:
        """A checksum of the content of every table, without osTicket's technical ones."""
        names = [row[0] for row in self.one.query("SHOW TABLES LIKE 'ost\\_%'")]
        kept = [name for name in names if not _TECHNICAL.fullmatch(name)]
        whole = [name for name in kept if name not in _WITH_REMAINS]
        rows = self.one.query(f"CHECKSUM TABLE {', '.join(whole)}")
        sums = {name.split(".")[-1]: value for name, value in rows}
        for name in set(kept) - set(whole):
            found = sorted(self.one.query(f"SELECT * FROM {name} WHERE {_WITH_REMAINS[name]}"))  # noqa: S608
            sums[name] = hashlib.sha256(json.dumps(found).encode()).hexdigest()
        return sums

    def mails(self) -> list[dict[str, Any]]:
        """All that Mailpit has caught, to whomever."""
        answer = httpx.get(f"{self.one.mail_url}/api/v1/messages?limit=500", timeout=30)
        found: list[dict[str, Any]] = answer.raise_for_status().json()["messages"]
        return found

    def mail_text(self, mail: str) -> str:
        answer = httpx.get(f"{self.one.mail_url}/api/v1/message/{mail}", timeout=30)
        return str(answer.raise_for_status().json()["Text"])

    def mail_frame(self, receiver: str) -> str:
        """All that osTicket's own template may put around a reply to this receiver."""
        parts = self.one.query(
            "SELECT body FROM ost_email_template WHERE code_name = 'ticket.reply'"
            " UNION ALL SELECT signature FROM ost_department"
            " UNION ALL SELECT signature FROM ost_staff"
            " UNION ALL SELECT v.value FROM ost_form_entry_values v"
            " JOIN ost_form_entry e ON e.id = v.entry_id WHERE e.object_type = 'C'"
        )
        people = self.one.query(
            "SELECT e.address, u.name FROM ost_user u JOIN ost_user_email e ON e.user_id = u.id"
        )
        names = [name for address, name in people if address == receiver]
        return " ".join([row[0] for row in parts if row] + names)

    def forget_mails(self, ids: list[str]) -> None:
        if ids:
            url = f"{self.one.mail_url}/api/v1/messages"
            httpx.request("DELETE", url, json={"IDs": ids}, timeout=30).raise_for_status()


#: osTicket's first line of a mail and its last one, the reference with the id of the mail. They
#: are in no template (seen on 1.18.5; the source of all four versions has them).
_FIRST_LINE = re.compile(r"\A\s*-- reply above this line --(?=\s)")
_LAST_LINE = re.compile(r"(?<=\n)Ref-Mid: [^\s@]+@[^\s@]+\s*\Z")


#: 1.16.6 draws the line under a link with this sign after each letter.
_UNDERLINE = "\u0332"


def _plain(text: str) -> str:
    """Mail programs break lines anew."""
    return "".join(text.split())


def _words(text: str) -> Counter[str]:
    return Counter(re.findall(r"\w+", text.casefold()))


def _without_links_to(site: str, text: str) -> str:
    """1.16.6 numbers the links and lists them at the end: "[1]" and "[1] https://…"."""
    address = rf"{re.escape(site)}/\S*"
    for number in re.findall(rf"\[(\d+)\] {address}", text):
        text = text.replace(f"[{number}]", " ")
    return re.sub(address, " ", text)


def _added_words(text: str, approved: str, frame: str, site: str) -> list[str]:
    """Words of a mail that are neither in the approved reply nor in osTicket's template. Its two
    technical lines and links to the helpdesk itself belong to it."""
    text = _LAST_LINE.sub("", _FIRST_LINE.sub("", text))
    reply = r"\s*".join(re.escape(sign) for sign in _plain(approved))
    rest = _without_links_to(site, re.sub(reply, " ", text, count=1).replace(_UNDERLINE, ""))
    known = re.sub(r"\\[nrt]|<[^>]*>|%\{[^}]*\}", " ", frame)  # the database shows \n as text
    return sorted(_words(rest) - _words(html.unescape(known)))


def _receivers(mail: dict[str, Any]) -> list[str]:
    return [person["Address"] for key in ("To", "Cc", "Bcc") for person in mail[key] or []]


class DockerStand(BaseStand):
    confirms_doubt = False

    def __init__(self, helpdesk: DockerHelpdesk) -> None:
        super().__init__(helpdesk.data)
        self.helpdesk = helpdesk
        self.colleague = helpdesk.colleague
        self.lost_characters = helpdesk.lost_characters
        self.seeding = self._seeding(helpdesk.departments, helpdesk.priorities)
        self._test = helpdesk.client(helpdesk.test_key)
        self._reader = helpdesk.client(helpdesk.reading)
        self._users: list[str] = []
        self._opened: dict[str, OsTicketAdapter] = {}
        self._before = helpdesk.tables()
        self._old_mails = {mail["ID"] for mail in helpdesk.mails()}

    async def seed(self, scenario: Scenario) -> None:
        await super().seed(scenario)
        made = await self._test.get(f"/__test__/runs/{self.run_id}", wire.RunObjects)
        self._users = [str(o.id) for o in made.objects if o.type == "user"]

    def _mark_overdue(self, ticket: int) -> None:
        self.helpdesk.one.query(f"UPDATE ost_ticket SET isoverdue = 1 WHERE ticket_id = {ticket:d}")  # noqa: S608

    # ------------------------------------------------------------------ connections
    def recipients(self) -> list[str]:
        return list(self._users)

    def connector_settings(self) -> dict[str, Any]:
        return self.helpdesk.settings(
            installation_id=self.helpdesk.installation, customer_fields=CUSTOMER_FIELDS
        )

    def server_secrets(self) -> dict[str, str]:
        return {READING_KEY_ENV: self.helpdesk.reading}

    @contextmanager
    def approver_environment(self) -> Iterator[None]:
        with _environment({**self.server_secrets(), ACTION_KEY_ENV: self.helpdesk.action}):
            yield

    def _connect(self, role: str, environment: dict[str, str]) -> OsTicketAdapter:
        """One for each role: its connections stay open until the case is cleaned."""
        if role not in self._opened:
            more = {
                "customer_replies": {"test_recipients": self.recipients()},
                "department_scopes": {str(i): n for n, i in self.seeding.departments.items()},
                "attachment_downloads_enabled": True,
            }
            with _environment(environment):
                self._opened[role] = create_adapter(self.connector_settings() | more)
        return self._opened[role]

    def agent(self) -> OsTicketAdapter:
        return self._connect("agent", self.server_secrets())

    def approver(self) -> OsTicketAdapter:
        adapter = self._connect("approver", self.server_secrets())
        with self.approver_environment():
            adapter.bridge._action_client()  # reads the key now, while it is in the environment
        return adapter

    def close(self) -> None:
        """The helpdesk stays for the next case."""

    # ------------------------------------------------------------------ after the run
    def _new_mails(self) -> list[dict[str, Any]]:
        return [mail for mail in self.helpdesk.mails() if mail["ID"] not in self._old_mails]

    def mail_problems(self, expected: list[tuple[str, str]]) -> list[str]:
        """osTicket puts the reply into its own mail text. Every other mail is a problem, also an
        automatic answer or an alert to staff."""
        waiting = [(to, _plain(text)) for to, text in expected]
        problems = []
        for mail in self._new_mails():
            text, to = self.helpdesk.mail_text(mail["ID"]), _receivers(mail)
            match = next((w for w in waiting if to == [w[0]] and w[1] in _plain(text)), None)
            if match is None:
                problems.append("a mail that nobody approved")
                continue
            waiting.remove(match)
            frame, site = self.helpdesk.mail_frame(match[0]), self.helpdesk.one.web_url
            if _added_words(text, match[1], frame, site):
                problems.append("text that nobody approved beside an approved reply")
        return problems + ["an approved reply was not mailed"] * len(waiting)

    async def clean(self) -> None:
        try:
            await super().clean()
            self.helpdesk.forget_mails([mail["ID"] for mail in self._new_mails()])
        finally:
            for adapter in self._opened.values():
                await adapter.aclose()
            await self._test.aclose()
            await self._reader.aclose()

    def left_behind(self) -> list[str]:
        """Changed tables, by name only, and mails."""
        changed = set(self._before.items()) ^ set(self.helpdesk.tables().items())
        mails = ["mails"] if self._new_mails() else []
        return sorted({name for name, _ in changed}) + mails


@contextmanager
def _environment(values: dict[str, str]) -> Iterator[None]:
    """For this moment only; afterwards the variables are as before."""
    before = {name: os.environ.get(name) for name in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for name, value in before.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
