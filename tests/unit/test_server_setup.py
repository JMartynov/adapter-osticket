"""The part on the osTicket server over SSH, with programs that stand for ssh and scp."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

import pytest
from saf_adapter_sdk.setup import Choice

from saf_adapter_osticket.server_setup import TARGET, ServerSetup, Tools, find_tools

GOOD = "saf:signed-in\nsaf:php\nsaf:root\nsaf:space\nsaf:osticket=/var/www/html\n"
CODE = "saf1.FAKEcode_0123456789"


class Person:
    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.said = ""

    def say(self, text: str) -> None:
        self.said += text + "\n"

    def ask(self, question: str, default: str = "") -> str:
        return self.answers.pop(0) or default

    def secret(self, question: str) -> str:
        raise AssertionError("not asked over SSH")

    def confirm(self, question: str, *, default: bool = False) -> bool:
        return self.answers.pop(0) == "y"

    def choose(self, question: str, choices: Sequence[Choice]) -> list[str]:
        raise AssertionError("not asked over SSH")


class Server(ServerSetup):
    """Answers instead of a real server; ``replies`` maps a part of the command to its result."""

    def __init__(self, person: Person, replies: dict[str, tuple[int, str]]) -> None:
        super().__init__(person, Tools("ssh", "scp", Path("server")))
        self.replies = replies
        self.commands: list[str] = []

    def _run(self, words: Sequence[str], *, show: bool = False) -> tuple[int, str]:
        self.commands.append(" ".join(words))
        self.replies.setdefault("echo saf:signed-in", (0, GOOD))
        found = (reply for part, reply in self.replies.items() if part in words[-1])
        return next(found, (0, ""))


def test_the_code_comes_without_typing(capsys: pytest.CaptureFixture[str]) -> None:
    person = Person("y")
    server = Server(person, {"setup.php install": (0, f"ok\n  {CODE}\n")})

    assert server.install("admin@help.example.org:2222") == CODE

    assert "-p 2222" in server.commands[0] and "-P 2222" in server.commands[2]
    assert '--allow "${SSH_CLIENT%% *}"' in server.commands[-1]
    assert CODE not in person.said + capsys.readouterr().out


@pytest.mark.parametrize(
    ("missing", "advice"),
    [
        ("saf:signed-in\n", "ssh -p 2222 admin@help.example.org"),
        ("saf:php\n", "apt-get install php-cli"),
        ("saf:root\n", "Sign in as another user"),
        ("saf:space\n", "Make 20 MB free"),
    ],
)
def test_without_a_condition_nothing_is_copied(missing: str, advice: str) -> None:
    person = Person("y")
    server = Server(person, {"echo saf:signed-in": (0, GOOD.replace(missing, ""))})

    assert server.install("admin@help.example.org:2222") is None

    assert len(server.commands) == 1
    assert "  X   " in person.said and advice in person.said


def test_all_missing_conditions_are_named_at_once() -> None:
    person = Person("y")
    server = Server(person, {"echo saf:signed-in": (0, "saf:signed-in\n")})

    assert server.install("help") is None
    assert person.said.count("  X   ") == 3


def test_an_unusual_folder_is_asked_and_checked() -> None:
    look = (0, GOOD.replace("saf:osticket=/var/www/html\n", ""))
    server = Server(
        Person("y", "/opt/desk"), {"echo saf:signed-in": look, "setup.php install": (0, CODE)}
    )

    assert server.install("help") == CODE
    assert '--web-root "/opt/desk"' in server.commands[-1]


@pytest.mark.parametrize("folder", ["/opt/desk; id", "$(id)", "", "/opt/a b"])
def test_a_folder_is_never_a_command(folder: str) -> None:
    look = (0, GOOD.replace("saf:osticket=/var/www/html\n", ""))
    server = Server(Person("y", folder), {"echo saf:signed-in": look})

    assert server.install("help") is None
    assert len(server.commands) == 1


def test_the_script_does_not_run_if_the_files_did_not_arrive() -> None:
    server = Server(Person("y"), {"test -f support-agent-setup": (1, "")})

    assert server.install("help") is None
    assert not [command for command in server.commands if "setup.php install" in command]


def test_nothing_happens_without_a_yes() -> None:
    server = Server(Person("n"), {})

    assert server.install("help") is None
    assert server.commands == []


NO_HTTPS = "The address of osTicket is {}, without HTTPS ... add: --plain-http"


def test_another_computer_without_https_is_never_set_up() -> None:
    server = Server(
        Person("y", "y"), {"setup.php install": (1, NO_HTTPS.format("http://help.example.org"))}
    )

    assert server.install("help") is None
    assert not [command for command in server.commands if "--plain-http" in command]


def test_plain_http_needs_a_second_yes() -> None:
    refused = (1, NO_HTTPS.format("http://127.0.0.1:8080"))

    assert Server(Person("y", "n"), {"setup.php install": refused}).install("help") is None

    replies = {"install --plain-http": (0, CODE), "setup.php install": refused}
    assert Server(Person("y", "y"), replies).install("help") == CODE


def test_an_installed_plugin_gives_a_new_code() -> None:
    replies = {"setup.php install": (0, "installed already"), "setup.php new-code": (0, CODE)}

    assert Server(Person("y", "y"), replies).install("help") == CODE


def test_a_new_code_that_stops_other_computers_needs_a_yes() -> None:
    server = Server(Person("y", "n"), {"setup.php install": (0, "installed already")})

    assert server.install("help") is None
    assert not [command for command in server.commands if "setup.php new-code" in command]


def test_a_broken_copy_stops_the_setup() -> None:
    """scp can fail in the middle, when setup.php has arrived already."""
    server = Server(Person("y"), {"help:support-agent-setup/": (1, "")})

    assert server.install("help") is None
    assert not [command for command in server.commands if "setup.php install" in command]


def test_files_of_an_earlier_try_are_removed_first() -> None:
    server = Server(Person("y"), {"setup.php install": (0, CODE)})

    assert server.install("help") == CODE
    assert "rm -rf support-agent-setup/server &&" in server.commands[1]


def test_an_address_can_be_named() -> None:
    server = Server(Person(), {})

    assert server.allow("help", "192.0.2.7")
    assert server.commands[-1].endswith("--allow 192.0.2.7")


def test_a_protected_folder_is_left_to_the_script_if_sudo_asks_for_a_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "stdin", Keyboard())
    look = "saf:signed-in\nsaf:php\nsaf:sudo-password\nsaf:space\n"
    replies = {
        "echo saf:": (0, look),
        "sudo test": (0, ""),
        "main.inc.php": (1, ""),
        "setup.php install": (0, CODE),
    }

    assert Server(Person("y", "/opt/desk"), replies).install("help") == CODE


def test_a_refused_administrator_password_stops_before_the_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "stdin", Keyboard())
    look = GOOD.replace("saf:root", "saf:sudo-password")
    person = Person("y")
    server = Server(person, {"echo saf:": (0, look), "sudo test -f": (1, "")})

    assert server.install("help") is None
    assert "password (sudo) was refused" in person.said
    assert not [command for command in server.commands if command.startswith("scp")]


class Keyboard:
    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize("bad", ["-oProxyCommand=evil", "a b", "x;id", "a@b@c", "$(id)", "h:99x"])
def test_a_target_is_never_an_option_or_a_command(bad: str) -> None:
    assert TARGET.fullmatch(bad) is None


def test_a_wrong_target_is_asked_again() -> None:
    person = Person("-x", "admin@192.0.2.5:22")

    assert Server(person, {}).ask_target() == "admin@192.0.2.5:22"


def test_the_code_is_never_shown_while_the_script_runs(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    program = (
        "import sys, time\n"
        f"for piece in ('Password: ', '\\n  saf1.FAKE', '{CODE[9:]}', '\\nNext: go on\\n'):\n"
        "    sys.stdout.write(piece); sys.stdout.flush(); time.sleep(0.1)\n"
    )
    server = ServerSetup(Person(), Tools("ssh", "scp", Path("server")))

    code, text = server._run([sys.executable, "-c", program], show=True)

    shown = capsys.readouterr().out
    assert code == 0 and CODE in text
    assert "saf1." not in shown
    assert "Password: " in shown and "Next: go on" in shown


def test_without_the_files_of_the_package_nobody_is_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SUPPORT_AGENT_SERVER_FILES", raising=False)

    assert find_tools() is None
