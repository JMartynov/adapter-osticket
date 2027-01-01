"""What the setup program does with answers of an osTicket server."""

from __future__ import annotations

import base64
import json
import socket
import ssl
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import certifi
import httpx
import pytest
from saf_adapter_sdk.setup import Access, Choice, HelpdeskError

from saf_adapter_osticket.config import READING_KEY_ENV, parse_settings
from saf_adapter_osticket.setup import LONG, PROBLEMS, SHORT, WARNINGS, Setup, checked, read_code

KEY = "FAKE" + "0123456789abcdef" * 4
HOST = "https://help.example.test"
HEALTH = {
    "ok": True,
    "contract": "1.3",
    "osticket_version": "1.18.5",
    "installation_id": "5f0c1b7a9e2d4c38",
    "capabilities": {"notes": True, "customer_replies": False, "apply_fields": []},
    "warnings": [],
}
Handler = Callable[[httpx.Request], httpx.Response]


def code(**changes: Any) -> str:
    data = {"v": 1, "url": HOST + SHORT, "key": KEY} | changes
    return "saf1." + base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


def access(url: str = HOST + SHORT, **settings: Any) -> Access:
    values = {"mode": "live", "bridge_url": url, "reading_key_env": READING_KEY_ENV}
    return Access(values | settings, {READING_KEY_ENV: KEY})


def setup(handler: Handler) -> Setup:
    return Setup(httpx.MockTransport(handler))


def codes(handler: Handler, wanted: Access | None = None) -> list[str]:
    return [finding.code for finding in setup(handler).examine(wanted or access())]


def refuse(status: int, error: str) -> Handler:
    return lambda _: httpx.Response(status, json={"ok": False, "error_code": error})


class Person:
    """Gives prepared answers."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.said: list[str] = []

    def say(self, text: str) -> None:
        self.said.append(text)

    def ask(self, question: str, default: str = "") -> str:
        return self.answers.pop(0) or default

    def secret(self, question: str) -> str:
        return self.answers.pop(0)

    def confirm(self, question: str, *, default: bool = False) -> bool:
        return self.answers.pop(0) == "y"

    def choose(self, question: str, choices: Sequence[Choice]) -> list[str]:
        return self.answers


# ------------------------------------------------------------------ the connection code


def test_a_code_with_line_breaks_is_read() -> None:
    text = code()

    assert read_code(f" {text[:40]}\n{text[40:]} ") == (HOST + SHORT, KEY)


@pytest.mark.parametrize("bad", ["", "hello", KEY, code()[:-30], code(key="short"), "saf1.ÄÖ"])
def test_a_bad_code_is_refused_without_repeating_it(bad: str) -> None:
    with pytest.raises(ValueError, match="code") as refused:
        read_code(bad)
    assert not bad or bad not in str(refused.value)


@pytest.mark.parametrize(
    "url", ["http://help.example.test", "ftp://x.test", "https://user:pw@help.example.test"]
)
def test_an_unprotected_address_is_refused_before_any_request(url: str) -> None:
    with pytest.raises(ValueError, match="https://"):
        read_code(code(url=url))


def test_an_address_without_the_path_is_completed() -> None:
    assert checked(HOST + "/") == HOST + SHORT
    assert checked(HOST + LONG) == HOST + LONG


# ------------------------------------------------------------------ examination


def test_a_working_access() -> None:
    assert codes(lambda _: httpx.Response(200, json=HEALTH)) == ["helpdesk", "read_only"]


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (403, "FORBIDDEN_IP"),
        (403, "HTTPS_REQUIRED"),
        (401, "UNAUTHORIZED"),
        (403, "FEATURE_DISABLED"),
    ],
)
def test_refusals_of_the_plugin_have_an_advice(status: int, error: str) -> None:
    [finding] = setup(refuse(status, error)).examine(access())

    assert (finding.level, finding.code) == ("problem", error)
    assert finding.advice and finding.repairable


@pytest.mark.parametrize(
    ("answer", "wanted"),
    [
        (httpx.Response(404, text="<html>Not found</html>"), "plugin_not_found"),
        (httpx.Response(200, text="<html>osTicket</html>"), "plugin_not_found"),
        (httpx.Response(500, text="oops"), "server_error"),
        (refuse(500, "INTERNAL_ERROR"), "server_error"),
        (httpx.Response(301, headers={"Location": "https://evil.example.test"}), "moved"),
        (httpx.Response(200, json=HEALTH | {"contract": "1.2"}), "contract"),
        (httpx.Response(200, json=HEALTH | {"contract": "2.0"}), "contract"),
        (httpx.Response(200, json=HEALTH | {"capabilities": {}}), "notes_impossible"),
    ],
)
def test_strange_answers(answer: httpx.Response | Handler, wanted: str) -> None:
    handler = (lambda _: answer) if isinstance(answer, httpx.Response) else answer

    assert codes(handler) == [wanted]


@pytest.mark.parametrize(
    ("error", "wanted"),
    [
        (httpx.ConnectError("[Errno 11001] getaddrinfo failed"), "host_unknown"),
        (httpx.ConnectError("[Errno 111] Connection refused"), "no_connection"),
        (httpx.ConnectError("CERTIFICATE_VERIFY_FAILED"), "certificate"),
        (httpx.ReadTimeout("slow"), "timeout"),
    ],
)
def test_failed_connections(error: httpx.TransportError, wanted: str) -> None:
    def fail(_: httpx.Request) -> httpx.Response:
        raise error

    assert codes(fail) == [wanted]


def test_a_redirect_is_not_followed_with_the_key() -> None:
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://evil.example.test/"})

    codes(answer)

    assert seen == ["help.example.test"]


def test_another_osticket_at_the_same_address_is_refused() -> None:
    bound = access(installation_id="another")

    assert codes(lambda _: httpx.Response(200, json=HEALTH), bound) == ["other_helpdesk"]


def test_warnings_are_explained_and_unknown_ones_left_out() -> None:
    health = HEALTH | {"warnings": [*WARNINGS, "<b>new</b>"]}

    found = codes(lambda _: httpx.Response(200, json=health))

    assert found[2:] == list(WARNINGS)


@pytest.mark.parametrize(
    ("count", "expected"),
    [
        ({"public": 0, "internal": 0}, ["articles_none"]),
        ({"public": 0, "internal": 4}, ["articles_internal"]),
        ({"public": 2, "internal": 4}, ["articles"]),
        (None, []),  # an older plugin
        ({"public": "2", "internal": None}, []),
    ],
)
def test_the_articles_are_counted(count: object, expected: list[str]) -> None:
    health = HEALTH | {"articles": count}

    assert codes(lambda _: httpx.Response(200, json=health))[2:] == expected


def test_switched_on_replies_are_a_warning() -> None:
    capabilities = {"notes": True, "customer_replies": True, "apply_fields": []}
    health = HEALTH | {"capabilities": capabilities}

    assert "actions_on" in codes(lambda _: httpx.Response(200, json=health))


def test_every_problem_says_what_to_do() -> None:
    assert all(text and advice for text, advice, _ in PROBLEMS.values())


# ------------------------------------------------------------------ repair


def test_the_longer_address_is_found_alone() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        found = request.url.path.startswith("/api/http.php/")
        return httpx.Response(200, json=HEALTH) if found else httpx.Response(404)

    better = setup(answer).repair(Person(), access(), "plugin_not_found")

    assert better is not None
    assert better.settings["bridge_url"] == HOST + LONG


def test_a_replaced_key_asks_for_a_new_code() -> None:
    new_key = "NEW1" + "0123456789abcdef" * 4
    person = Person("nonsense", code(key=new_key))

    better = setup(refuse(401, "UNAUTHORIZED")).repair(person, access(), "UNAUTHORIZED")

    assert better is not None
    assert better.keys == {READING_KEY_ENV: new_key}


def test_a_new_address_must_be_protected_too() -> None:
    person = Person("http://new.example.test", "https://new.example.test")

    better = setup(refuse(500, "x")).repair(person, access(), "no_connection")

    assert better is not None
    assert better.settings["bridge_url"] == "https://new.example.test" + SHORT


def test_nobody_wants_to_try_again() -> None:
    assert setup(refuse(403, "x")).repair(Person("n"), access(), "FORBIDDEN_IP") is None


# ------------------------------------------------------------------ results


def test_the_stored_settings_are_bound_and_valid() -> None:
    settled = setup(lambda _: httpx.Response(200, json=HEALTH)).settled(access())

    settings = parse_settings(settled.settings)

    assert settings.installation_id == HEALTH["installation_id"]
    assert settings.customer_replies is None and not settings.apply_fields


def test_tickets_are_shown_on_one_line_without_control_characters() -> None:
    item = {"ticket_id": 7, "number": "482913", "subject": "FAKE\x1b[2J\nsubject " + "x" * 200}

    [choice] = setup(lambda _: httpx.Response(200, json={"ok": True, "items": [item]})).tickets(
        access()
    )

    assert choice.value == "7"
    assert choice.label.isprintable() and len(choice.label) < 90


def test_the_key_goes_only_into_the_header() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-API-Key"] == KEY
        assert KEY not in str(request.url)
        return httpx.Response(200, json=HEALTH)

    assert codes(answer) == ["helpdesk", "read_only"]
    assert KEY not in repr(access())


@pytest.mark.parametrize("problem", ["UNAUTHORIZED", "no_connection", "plugin_not_found"])
def test_a_repair_keeps_the_mark_of_this_osticket(problem: str) -> None:
    bound = access(installation_id="other", ca_file=certifi.where())
    answer = code() if problem == "UNAUTHORIZED" else HOST

    def nothing(_: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    better = setup(nothing).repair(Person(answer), bound, problem)

    assert better is not None
    assert better.settings["installation_id"] == "other"
    assert better.settings["ca_file"] == certifi.where()


def test_tickets_that_cannot_be_read_are_not_an_empty_list() -> None:
    with pytest.raises(HelpdeskError) as failed:
        setup(refuse(500, "INTERNAL_ERROR")).tickets(access())

    assert failed.value.finding.code == "server_error"


def test_the_authority_of_a_company_can_be_named(tmp_path: Path) -> None:
    empty = tmp_path / "FAKE.pem"
    empty.write_text("no certificate", encoding="utf-8")
    desk = setup(refuse(500, "x"))
    good = Path(certifi.where())

    assert desk.repair(Person(""), access(), "certificate") is None
    assert desk.repair(Person(str(empty)), access(), "certificate") is None
    better = desk.repair(Person(f'"{good}"'), access(), "certificate")

    assert better is not None
    assert Path(better.settings["ca_file"]) == good.resolve()


def test_a_lost_file_of_the_authority_is_a_normal_problem() -> None:
    assert codes(refuse(500, "x"), access(ca_file="FAKE-gone.pem")) == ["certificate"]


def test_the_wrong_address_is_not_allowed_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def over_ssh(dialog: object, work: str, address: str = "") -> str:
        asked.append(address)
        return "done"

    monkeypatch.setattr(Setup, "_over_ssh", staticmethod(over_ssh))
    desk = setup(refuse(403, "FORBIDDEN_IP"))

    desk.repair(Person(), access(), "FORBIDDEN_IP")
    desk.repair(Person("192.0.2.7"), access(), "FORBIDDEN_IP")
    desk.repair(Person("nonsense", "n"), access(), "FORBIDDEN_IP")

    assert asked == ["", "192.0.2.7"]


def test_an_ssh_attempt_that_did_not_work_is_not_blamed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Setup, "_over_ssh", staticmethod(lambda *_: None))
    desk, person = setup(refuse(403, "FORBIDDEN_IP")), Person("n", "n")

    desk.repair(person, access(), "FORBIDDEN_IP")
    desk.repair(person, access(), "FORBIDDEN_IP")

    assert "was not the right one" not in person.said


@pytest.mark.parametrize(
    ("cause", "code"),
    [
        (ssl.SSLCertVerificationError("Eine FAKE Zertifikatkette"), "certificate"),
        (socket.gaierror(11001, "Der FAKE Host ist unbekannt"), "host_unknown"),
        (ConnectionRefusedError("FAKE abgelehnt"), "no_connection"),
    ],
)
def test_an_error_in_another_language_is_recognised(cause: OSError, code: str) -> None:
    def fail(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(str(cause)) from cause

    assert codes(fail) == [code]
