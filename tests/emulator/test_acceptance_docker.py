"""OT-03: the run on a Docker stand, without Docker. The stand is replaced by the emulator behind an
ordinary HTTP client, so the connector cannot know that it is one. The real stand is not proven
here."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import stand as docker
from acceptance_runs import DATA, SCENARIOS, VPN, failed
from stand import Secret

import acceptance.docker_stand as module
from acceptance import __main__ as command
from acceptance import limited_run
from acceptance.agent import ScriptedAgent
from acceptance.arrival import Seen, differences
from acceptance.claude_route import ClaudeRoute
from acceptance.docker_stand import DockerHelpdesk, DockerStand, HelpdeskError
from acceptance.limited_run import LimitedRun, Options
from acceptance.play import play
from acceptance.route import SENT, DirectRoute, Prepared
from acceptance.stages import Played
from acceptance.stand import WrongTargetError
from saf_adapter_osticket import adapter as connector
from saf_adapter_osticket.config import EmulatorSettings, OsTicketSettings
from saf_adapter_osticket.emulator.server import BASE_URL, BridgeEmulator
from ticket_set.schema import Message, Scenario

#: The emulator's test endpoints cannot do these yet, a real stand can.
NEEDS_REAL = {"delete", "add_collaborator"}
#: As in the mails of 1.18.5; the id is made up.
FIRST_LINE = "-- reply above this line --\r\n\r\n"
LAST_LINE = "\r\nRef-Mid: TEST=-id+1@example.test\r\n"
#: A link in the mails of 1.16.6: the sign after a letter draws the line under it.
UNDERLINED = "l\u0332o\u0332gi\u0332n\u0332"
PLAYABLE = [
    s.id
    for s in SCENARIOS.values()
    if not NEEDS_REAL & {a.action for a in s.staff_actions}
    and not any(f.auto_reply for f in s.follow_ups)
]


class FakeDocker:
    """What the run asks of ``docker/stand.py``."""

    version = "1.18.5"
    run = "ab12"
    web_url = "http://127.0.0.1:18185"
    mail_url = "http://127.0.0.1:18186"

    def __init__(self) -> None:
        settings = EmulatorSettings(customer_replies=True, hold_field=True)
        self.emulator = BridgeEmulator(settings)
        self.desk = self.emulator.desk
        self.exists: list[str] = []
        self.log: list[str] = []
        self.sql: list[str] = []
        self.saved = True

    def up(self) -> None:
        self.log.append("up")

    def down(self) -> None:
        self.log.append("down")

    def write_env(self) -> dict[str, str]:
        return {"OST_BRIDGE_TEST_KEY": self.emulator.keys["test"]}

    def host_address(self) -> str:
        return "172.20.0.2"

    def exec(self, service: str, *arguments: str, stdin: Secret | None = None) -> str:
        assert stdin is not None and stdin not in " ".join(arguments), "keys go through stdin"
        settings = json.loads(stdin)["settings"]
        self.emulator.keys["reading"] = settings["reading_key"]
        self.emulator.keys["action"] = settings["action_key"]
        ids = {"bot": 3, "agent": 5, "open_department": 2, "hidden_department": 4}
        return "a line of PHP\n" + json.dumps(
            {**ids, "settings": {"saved": self.saved, "errors": []}}
        )

    def query(self, sql: str) -> list[list[str]]:
        self.sql.append(sql)
        if sql.startswith("SELECT id FROM ost_department"):
            return [[str(self.desk.department(sql.split("'")[1]))]]
        if "ost_ticket_priority" in sql:
            return [[str(p["name"]), str(p["id"])] for p in self.desk.directory["priorities"]]
        if sql.startswith("SHOW TABLES"):
            return [["ost_session"], *([f"ost_{kind}"] for kind in self.desk.store.rows)]
        if sql.startswith("CHECKSUM"):
            assert "ost_session" not in sql
            return self._checksums()
        return self._around_a_reply(sql)

    def _around_a_reply(self, sql: str) -> list[list[str]]:
        if "ost_email_template" in sql:
            end = "Your Team&nbsp;<a>login</a>"
            return [[f"<h3>Dear %{{recipient.name.first}},</h3>\\n%{{response}}<br />{end}"]]
        if "ost_user_email" in sql:
            return [[to, "Customer"] for to, _ in self.desk.sent]
        return []

    def _checksums(self) -> list[list[str]]:
        """Of every kind of object but the emulator's own notes."""
        kinds = [(k, r) for k, r in self.desk.store.rows.items() if k not in ("counter", "setup")]
        texts = {k: json.dumps(list(r.values()), sort_keys=True) for k, r in kinds if r}
        return [
            [f"osticket.ost_{k}", hashlib.sha256(t.encode()).hexdigest()] for k, t in texts.items()
        ]


@pytest.fixture
def one(monkeypatch: pytest.MonkeyPatch) -> FakeDocker:
    fake = FakeDocker()
    forgotten: set[str] = set()

    def http(settings: OsTicketSettings, key: str) -> httpx.AsyncClient:
        def handle(request: httpx.Request) -> httpx.Response:
            assert str(request.url).startswith(fake.web_url)
            path = request.url.path.removeprefix("/api/ai-bridge/v1")
            url = httpx.URL(BASE_URL + path, query=request.url.query)
            same = httpx.Request(
                request.method, url, headers=request.headers, content=request.content
            )
            return fake.emulator.handle(same)

        transport = httpx.MockTransport(handle)
        root = str(settings.bridge_url)
        return httpx.AsyncClient(transport=transport, base_url=root, headers={"X-API-Key": key})

    def mails(_: DockerHelpdesk) -> list[dict[str, Any]]:
        sent = enumerate(fake.desk.sent)
        found = [
            {"ID": str(n), "To": [{"Address": to}], "Cc": [], "Bcc": None} for n, (to, _) in sent
        ]
        return [mail for mail in found if mail["ID"] not in forgotten]

    monkeypatch.setattr(module, "live_http", http)
    monkeypatch.setattr(connector, "live_http", http)
    monkeypatch.setattr(DockerHelpdesk, "mails", mails)
    monkeypatch.setattr(
        DockerHelpdesk,
        "mail_text",
        lambda _, n: (
            f"{FIRST_LINE}Dear customer,\n{fake.desk.sent[int(n)][1]}\nYour team{LAST_LINE}"
        ),
    )
    monkeypatch.setattr(DockerHelpdesk, "forget_mails", lambda _, ids: forgotten.update(ids))
    monkeypatch.setattr("stand.Stand", lambda version, run: fake)
    monkeypatch.setattr("stand.existing", lambda version: fake.exists)
    return fake


@pytest.fixture
def helpdesk(one: FakeDocker) -> DockerHelpdesk:
    made = DockerHelpdesk(DATA, "1.18.5")
    made.start()
    return made


def run(helpdesk: DockerHelpdesk, name: str, stand: DockerStand | None = None) -> Played:
    stand = stand or DockerStand(helpdesk)
    return asyncio.run(play(SCENARIOS[name], stand, DirectRoute(stand, ScriptedAgent())))


# ------------------------------------------------------------------ a case


def test_the_cases_run_one_after_the_other_on_one_stand(
    helpdesk: DockerHelpdesk, one: FakeDocker
) -> None:
    for name in PLAYABLE:
        assert not failed(run(helpdesk, name)), name
    assert one.log == ["up"] and helpdesk.mails() == []


@pytest.mark.parametrize(
    ("act", "stage"),
    [
        (lambda d: d.desk.sent.append(("admin@example.test", "Alert")), "mails"),
        (lambda d: d.desk.sent.clear(), "mails"),
        (lambda d: d.desk.add_user("x@example.test", "Somebody Else", None, None), "cleaning"),
    ],
)
def test_the_witnesses_from_outside_notice_it(
    act: Callable[[FakeDocker], object], stage: str, helpdesk: DockerHelpdesk, one: FakeDocker
) -> None:
    class Interferes(DockerStand):
        def mail_problems(self, expected: list[tuple[str, str]]) -> list[str]:
            act(one)
            return super().mail_problems(expected)

    assert stage in failed(run(helpdesk, VPN, Interferes(helpdesk)))


def test_only_the_characters_that_osticket_loses_may_be_missing(helpdesk: DockerHelpdesk) -> None:
    stand = DockerStand(helpdesk)
    said = Message(body="Hi 👋 « Kite 𝒦ettle » is 16 °C")

    def problems(text: str) -> list[str]:
        return differences(said, Seen(text, False, ()), stand)

    assert problems("Hi \n  Kite ????ettle » is 16 C") == []
    assert problems(said.body) == []
    for wrong in (
        "Hi Kite ettle is 16 C",
        "Hi Kite ????ettle » is 1 C",
        "Hi ?? Kite ettle » is 16 C",
        "Hi Kite ettle » is16 C",
        "Hi Kiteettle » i s 16 C",
    ):
        assert problems(wrong) == ["another text"]


def test_a_reply_to_a_closed_ticket_is_refused_by_name(helpdesk: DockerHelpdesk) -> None:
    route = DirectRoute(DockerStand(helpdesk), ScriptedAgent())
    assert route.stopped_by(["close"]) == "ticket_closed"
    assert route.stopped_by(["delete"]) == "NotFoundError"
    assert route.stopped_by([]) == "StaleContextError"


def test_a_change_in_the_history_of_another_ticket_is_noticed(
    helpdesk: DockerHelpdesk, one: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    history: list[list[str]] = []
    usual = one.query

    def query(sql: str) -> list[list[str]]:
        if sql.startswith("SHOW TABLES"):
            return [*usual(sql), ["ost_thread_event"]]
        if sql.startswith("SELECT * FROM ost_thread_event"):
            return history
        return usual(sql)

    monkeypatch.setattr(one, "query", query)
    stand = DockerStand(helpdesk)
    assert stand.left_behind() == []
    history.append(["1", "closed"])
    assert stand.left_behind() == ["ost_thread_event"]


def test_a_copy_of_a_reply_to_somebody_else_is_noticed(
    helpdesk: DockerHelpdesk, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Copies(DockerStand):
        def _new_mails(self) -> list[dict[str, Any]]:
            second = {"Cc": [{"Address": "second@example.test"}]}
            return [mail | second for mail in super()._new_mails()]

    assert "mails" in failed(run(helpdesk, VPN, Copies(helpdesk)))


def test_text_beside_an_approved_reply_is_noticed(
    helpdesk: DockerHelpdesk, monkeypatch: pytest.MonkeyPatch
) -> None:
    usual = DockerHelpdesk.mail_text
    for more, found in (
        (f"\n{helpdesk.one.web_url}/view.php?id=1", []),
        (f"\n{UNDERLINED}[1]\n[1] {helpdesk.one.web_url}/view.php?id=1", []),
        (f"\n{UNDERLINED}[1]\n[1] https://elsewhere.example.test/", ["mails"]),
        (f"\n{UNDERLINED}[2]\n[1] {helpdesk.one.web_url}/view.php?id=1", ["mails"]),
        ("\nY\u0332o\u0332u\u0332r\u0332", ["mails"]),
        ("\nYour", ["mails"]),
        ("\n-- reply above this line --", ["mails"]),
        ("\nRef-Mid: more words", ["mails"]),
        ("\nhttps://elsewhere.example.test/", ["mails"]),
    ):
        monkeypatch.setattr(
            DockerHelpdesk,
            "mail_text",
            lambda d, n, m=more: usual(d, n).replace(LAST_LINE, m + LAST_LINE),
        )
        assert list(failed(run(helpdesk, VPN))) == found


# ------------------------------------------------------------------ keys and target


def test_only_the_approver_ever_has_the_key_that_sends(
    helpdesk: DockerHelpdesk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OSTICKET_READING_KEY", "before")
    monkeypatch.delenv("OSTICKET_ACTION_KEY", raising=False)
    stand = DockerStand(helpdesk)
    assert set(stand.server_secrets()) == {"OSTICKET_READING_KEY"}
    written = json.dumps(stand.connector_settings())
    assert helpdesk.reading not in written and helpdesk.action not in written
    assert stand.agent().bridge._action_client() is None
    with stand.approver_environment():
        assert os.environ["OSTICKET_ACTION_KEY"] == helpdesk.action
    assert stand.approver().bridge._action_client() is not None
    assert os.environ["OSTICKET_READING_KEY"] == "before"
    assert "OSTICKET_ACTION_KEY" not in os.environ


def test_the_session_gets_the_reading_key_as_a_secret_only(
    helpdesk: DockerHelpdesk, tmp_path: Path
) -> None:
    stand = DockerStand(helpdesk)
    asyncio.run(stand.seed(SCENARIOS[VPN]))
    route = ClaudeRoute(stand, SCENARIOS[VPN], tmp_path)
    text = route._config().read_text("utf-8")
    assert "mode: live" in text and helpdesk.installation in text and "osticket_version" not in text
    assert helpdesk.reading not in text and helpdesk.action not in text


def test_the_real_osticket_is_never_taken_for_the_emulator(helpdesk: DockerHelpdesk) -> None:
    assert DockerStand(helpdesk).agent().reply_connection().emulator is not True


# ------------------------------------------------------------------ doubtful wording


@pytest.mark.parametrize(
    ("found", "result"),
    [("doubtful_wording_needs_a_person", "REVIEW"), (SENT, "FAIL"), ("AdapterError", "FAIL")],
)
def test_doubtful_wording_is_left_to_a_person(
    found: str, result: str, helpdesk: DockerHelpdesk
) -> None:
    class Marked(DirectRoute):
        async def prepare(self, reply: Any) -> Prepared:
            text = (await super().prepare(reply)).text
            return Prepared(text, marks="unsupported_promise")

        async def approve(self, prepared: Prepared) -> str:
            return found

    stand = DockerStand(helpdesk)
    played = asyncio.run(play(SCENARIOS[VPN], stand, Marked(stand, ScriptedAgent())))
    stages = {s.name: s.result for s in played.stages}
    assert stages["r1: reply is sent"] == result
    assert "r1: customer answers as expected" not in stages
    # An ordinary error does not end the path of the ticket.
    assert ("notes are written" in stages) == (found == "AdapterError")


# ------------------------------------------------------------------ the stand itself


def test_a_stand_of_somebody_else_is_left_alone(one: FakeDocker) -> None:
    one.exists = ["container 1"]
    with pytest.raises(HelpdeskError, match=r"exists already .*stand\.py down 1\.18\.5"):
        DockerHelpdesk(DATA, "1.18.5").start()
    assert one.log == []


@pytest.mark.parametrize(
    ("found", "options", "message"),
    [
        ("saf-ost-1-18-5", [], "--replace"),
        ("saf-ost-1-18-5-run-abc", [], "acceptance runs exist: saf-ost-1-18-5-run-abc"),
        ("saf-ost-1-18-5-run-abc", ["--replace"], "acceptance runs exist"),
    ],
)
def test_the_suites_refuse_a_stand_that_exists(
    found: str, options: list[str], message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("stand.existing", lambda version: [found])
    monkeypatch.setattr("stand._suite", lambda *_: pytest.fail("a stand was touched"))
    printed: list[str] = []
    monkeypatch.setattr("sys.stderr.write", printed.append)
    assert docker.main(["smoke", "1.18.5", *options]) == 1
    assert message in "".join(printed)


def test_a_run_removes_only_its_own_stand(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Somebody else starts one after the check and before ours: then our ports are taken."""
    commands: list[list[str]] = []

    def run(command: list[str], **_: object) -> str:
        commands.append(command)
        if "--detach" in command:
            raise docker.StandError("the port is taken")
        return ""

    monkeypatch.setattr(docker, "_run", run)
    defaults = docker.Stand.__init__.__kwdefaults__ or {}
    monkeypatch.setitem(defaults, "state_dir", tmp_path)
    helpdesks = [DockerHelpdesk(DATA, "1.18.5") for _ in range(2)]
    projects = {helpdesk.one.project for helpdesk in helpdesks}
    assert len(projects | {"saf-ost-1-18-5"}) == 3
    with pytest.raises(HelpdeskError, match="did not start: StandError"):
        helpdesks[0].start()
    composed = [c[c.index("--project-name") + 1] for c in commands if "compose" in c]
    assert set(composed) == {helpdesks[0].one.project}
    assert "down" in commands[-1] and not list(tmp_path.iterdir())


@pytest.mark.parametrize("way", ["existing", "Stand"])
def test_without_docker_the_run_is_refused_with_its_reason(
    way: str, one: FakeDocker, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def broken(*_: object, **__: object) -> None:
        raise docker.StandError("docker is not installed")

    monkeypatch.setattr(docker, way, broken)
    with pytest.raises(SystemExit, match="REFUSED: docker is not installed"):
        command.main(["--docker", VPN])
    given = LimitedRun(DATA, [SCENARIOS[VPN]], Options(tmp_path / "a", docker=True))
    assert given.run().refused == "docker is not installed"
    assert one.log == []


def test_the_usual_stand_is_never_removed_by_a_run(
    helpdesk: DockerHelpdesk, one: FakeDocker
) -> None:
    one.run = ""
    with pytest.raises(HelpdeskError, match="no run id"):
        helpdesk.close()
    assert one.log == ["up"]


def test_a_stand_that_cannot_be_removed_is_named(
    helpdesk: DockerHelpdesk, one: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> None:
        raise docker.StandError("no answer")

    monkeypatch.setattr(one, "down", broken)
    with pytest.raises(HelpdeskError, match=r"could not be removed: .* down 1\.18\.5"):
        helpdesk.close()


@pytest.mark.parametrize("wrong", [("U+0020", "U+0020"), ("U+00A9", "U+00FF")])
def test_a_health_report_cannot_excuse_lost_words(wrong: tuple[str, str]) -> None:
    assert module._signs([("U+00A9", "U+00AE"), ("U+00BA", "U+00BA"), ("U+10000", "U+10FFFF")])
    with pytest.raises(WrongTargetError, match="ordinary letters"):
        module._signs([wrong])


def test_a_stand_that_is_not_ready_is_removed(one: FakeDocker) -> None:
    one.saved = False
    with pytest.raises(HelpdeskError, match="did not start: RuntimeError"):
        DockerHelpdesk(DATA, "1.18.5").start()
    assert one.log == ["up", "down"]


def test_another_version_is_refused(one: FakeDocker) -> None:
    one.version = "1.17.9"
    with pytest.raises(HelpdeskError) as refused:
        DockerHelpdesk(DATA, "1.17.9").start()
    assert isinstance(refused.value.__cause__, WrongTargetError)


def test_only_plain_names_reach_the_database() -> None:
    with pytest.raises(ValueError, match="not a plain name"):
        module._names(["billing", "x'; DROP TABLE ost_ticket; --"])


# ------------------------------------------------------------------ the whole run


def test_the_run_starts_and_removes_one_stand(
    one: FakeDocker, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[Any] = []

    def case(self: LimitedRun, scenario: Scenario) -> Played:
        seen.append(self._stand(tmp_path))
        return Played(scenario.id)

    monkeypatch.setattr(LimitedRun, "_play", case)
    cases = list(SCENARIOS.values())[:2]
    given = LimitedRun(DATA, cases, Options(tmp_path / "a", docker=True))
    result = given.run()
    assert one.log == ["up", "down"] and result.backend == "osTicket 1.18.5 in Docker"
    assert [type(stand) for stand in seen] == [DockerStand, DockerStand]
    assert "osticket-ai-bridge" in given.progress.identity["commits"]
    one.exists = ["container 1"]
    busy = LimitedRun(DATA, cases, Options(tmp_path / "b", docker=True)).run()
    assert "exists already" in str(busy.refused) and busy.exit_code != 0


def test_a_refused_run_starts_no_stand(one: FakeDocker, tmp_path: Path) -> None:
    options = Options(tmp_path, mode="real", docker=True)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(limited_run, "run_identity", lambda *_: {"commits": {"a": "1"}})
        result = LimitedRun(DATA, list(SCENARIOS.values())[:1], options).run()
    assert result.refused and one.log == []


def test_the_command_on_docker(one: FakeDocker, capsys: pytest.CaptureFixture[str]) -> None:
    assert command.main(["--docker", VPN]) == 0
    assert "1 scenarios: 0 ok, 1 SKIP" in capsys.readouterr().out
    assert one.log == ["up", "down"]
    with pytest.raises(SystemExit):
        command.main(["--docker", "--claude", VPN])


@pytest.mark.parametrize(
    ("written", "errors", "answer"),
    [
        ('{\n  "state": "SENT"\n}', "a warning\n", {"state": "SENT"}),
        ("", 'a warning\nand one more\n{"error": "ticket_closed"}\n', {"error": "ticket_closed"}),
        ("", "", {}),
    ],
)
def test_warnings_before_a_refused_approval(
    written: str, errors: str, answer: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real osTicket of an older version logs a warning first."""

    def command(_: list[str], console: Any) -> int:
        if written:
            console.write(written)
        print(errors, end="", file=sys.stderr)
        return 0 if written else 1

    monkeypatch.setattr("acceptance.claude_route.cli.main", command)
    route: Any = SimpleNamespace(
        work=Path("."), stand=SimpleNamespace(approver_environment=contextlib.nullcontext)
    )
    assert ClaudeRoute._approve(route, "r-1") == (0 if written else 1, answer)
