"""Smoke tests of one stand (T-07). Run them with ``python docker/stand.py smoke <version>``.

The order matters: the stand is started once, and the last test removes it.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
import stand
from panel import StaffPanel
from stand import Secret

pytestmark = pytest.mark.osticket_docker

SUBJECT = "Drucker im Büro: Größe falsch, принтер не работает"
MESSAGE = "Grüße aus Köln — ÄÖÜ äöü ß\nПривет, у меня вопрос\nZweite Zeile"
EMOJI = "Danke \U0001f600 gut \U0001f44d Ende"
CUSTOMER = "kunde@example.com"
PLUGIN_FOLDER = "/var/www/html/include/plugins/ai-bridge"


@dataclass
class Running:
    stand: stand.Stand
    # Not shown in a test report: generated passwords and the key.
    env: dict[str, str] = field(repr=False)
    api_key: str = field(default="", repr=False)
    first_ticket: str = ""


@pytest.fixture(scope="module")
def running() -> Iterator[Running]:
    one = stand.Stand(os.environ["OST_STAND"], tmpfs=os.environ.get("OST_TMPFS") == "1")
    if one.leftovers() and os.environ.get("OST_REPLACE") != "1":
        pytest.fail(f"a stand for {one.version} exists already; it is left untouched")
    one.down()
    try:
        one.up()
        yield Running(one, one.write_env())
    finally:
        one.down()


def _create_ticket(running: Running, subject: str, message: str) -> str:
    response = httpx.post(
        f"{running.stand.web_url}/api/tickets.json",
        headers={"X-API-Key": running.api_key},
        json={"name": "Erika Beispiel", "email": CUSTOMER, "subject": subject}
        | {"message": f"data:text/plain;charset=utf-8,{message}"},
        timeout=60,
    )
    assert response.status_code == 201, response.text[:300]
    return response.text.strip()


def _stored(running: Running, number: str) -> tuple[str, str]:
    assert number.isdigit()
    row = running.stand.query(
        "SELECT HEX(c.subject), HEX(e.body) FROM ost_ticket t"  # noqa: S608 - digits only
        " JOIN ost_ticket__cdata c ON c.ticket_id = t.ticket_id"
        " JOIN ost_thread h ON h.object_id = t.ticket_id AND h.object_type = 'T'"
        f" JOIN ost_thread_entry e ON e.thread_id = h.id WHERE t.number = '{number}'"
    )[0]
    subject, body = (bytes.fromhex(value).decode("utf-8") for value in row)
    return subject, body


def test_containers_are_healthy(running: Running) -> None:
    states = running.stand.states()
    assert set(states) == {"osticket", "db", "mailpit", "gateway"}
    assert set(states.values()) == {"healthy"}, states


def test_only_the_gateway_has_local_ports(running: Running) -> None:
    published = {
        name: [binding for bindings in ports.values() for binding in bindings or []]
        for name, box in running.stand.containers().items()
        if (ports := box["NetworkSettings"]["Ports"])
    }
    assert {name for name, bindings in published.items() if bindings} == {"gateway"}
    assert {binding["HostIp"] for binding in published["gateway"]} == {"127.0.0.1"}
    assert {int(binding["HostPort"]) for binding in published["gateway"]} == {
        running.stand.spec.web_port,
        running.stand.spec.mail_port,
    }


def test_every_container_has_limits(running: Running) -> None:
    for name, box in running.stand.containers().items():
        for limit in ("Memory", "NanoCpus", "PidsLimit"):
            assert (box["HostConfig"][limit] or 0) > 0, f"{name}: {limit}"


def test_only_the_gateway_is_outside_the_internal_network(running: Running) -> None:
    inside = f"{running.stand.project}_inside"
    assert running.stand.network(inside)["Internal"] is True
    for name, box in running.stand.containers().items():
        others = set(box["NetworkSettings"]["Networks"]) - {inside}
        assert bool(others) == (name == "gateway"), f"{name}: {others}"


def test_osticket_cannot_reach_the_internet(running: Running) -> None:
    """An address, not a name: a name would fail for lack of DNS and prove nothing."""
    assert not running.stand.can_connect("1.1.1.1", 443)


def test_osticket_reaches_the_mail_catcher(running: Running) -> None:
    assert running.stand.can_connect("mailpit", 1025)


def test_osticket_code_is_unmodified(running: Running) -> None:
    assert running.stand.core_differences() == []


def test_a_changed_core_file_would_be_noticed(running: Running) -> None:
    target = "/var/www/html/index.php"
    running.stand.exec("osticket", "sh", "-c", f"cp {target} /tmp/keep; echo >> {target}")
    try:
        assert any("index.php" in line for line in running.stand.core_differences())
    finally:
        running.stand.exec("osticket", "sh", "-c", f"cat /tmp/keep > {target}; rm /tmp/keep")
    assert running.stand.core_differences() == []


def test_a_comparison_that_fails_is_an_error(running: Running) -> None:
    target = "/var/www/html/index.php"
    running.stand.exec("osticket", "sh", "-c", f"mv {target} /tmp/keep; ln -s /nowhere {target}")
    try:
        with pytest.raises(stand.StandError):
            running.stand.core_differences()
    finally:
        running.stand.exec("osticket", "sh", "-c", f"rm {target}; mv /tmp/keep {target}")


def test_the_expected_version_is_installed(running: Running) -> None:
    text = running.stand.exec("osticket", "cat", "/var/www/html/bootstrap.php")
    assert f"'v{running.stand.version}'" in text


def test_the_installer_is_gone(running: Running) -> None:
    for path in ("/setup/", "/setup/install.php"):
        assert httpx.get(f"{running.stand.web_url}{path}", timeout=30).status_code == 404


def test_the_staff_login_page_works(running: Running) -> None:
    page = httpx.get(f"{running.stand.web_url}/scp/login.php", timeout=30)
    assert page.status_code == (422 if running.stand.version == "1.16.6" else 200)
    assert 'name="passwd"' in page.text


def test_admin_login_api_key_and_plugin(running: Running) -> None:
    with StaffPanel(running.stand.web_url) as panel:
        panel.login(running.env["OST_ADMIN_USER"], Secret(running.env["OST_ADMIN_PASSWORD"]))
        assert "AI Bridge" in panel.installable_plugins()
        running.api_key = panel.create_api_key(running.stand.host_address())


def test_the_plugin_folder_is_read_only(running: Running) -> None:
    assert "plugin.php" in running.stand.exec("osticket", "ls", PLUGIN_FOLDER)
    with pytest.raises(stand.StandError):
        running.stand.exec("osticket", "touch", f"{PLUGIN_FOLDER}/written")


def test_the_api_refuses_a_wrong_key(running: Running) -> None:
    response = httpx.post(
        f"{running.stand.web_url}/api/tickets.json",
        headers={"X-API-Key": "WRONG"},
        json={},
        timeout=30,
    )
    assert response.status_code == 401


def test_ticket_text_is_stored_correctly(running: Running) -> None:
    number = running.first_ticket = _create_ticket(running, SUBJECT, MESSAGE)
    subject, body = _stored(running, number)
    assert subject == SUBJECT
    assert [line.strip() for line in body.replace("<br />", "").splitlines()] == MESSAGE.split("\n")


def test_osticket_drops_emoji_and_keeps_the_rest(running: Running) -> None:
    """osTicket's own behaviour in all versions: these emoji are removed before saving."""
    number = _create_ticket(running, "Emoji", EMOJI)
    _, body = _stored(running, number)
    assert body.split() == ["Danke", "gut", "Ende"]


def test_the_automatic_answer_arrives_in_mailpit(running: Running) -> None:
    def mails() -> list[dict[str, Any]]:
        found = httpx.get(f"{running.stand.mail_url}/api/v1/messages", timeout=30).json()
        return [m for m in found["messages"] if m["To"] and m["To"][0]["Address"] == CUSTOMER]

    deadline = time.monotonic() + 30
    while not (received := mails()) and time.monotonic() < deadline:
        time.sleep(1)
    subjects = [mail["Subject"] for mail in received]
    assert any(running.first_ticket in subject for subject in subjects), subjects


def test_osticket_code_is_still_unmodified_after_use(running: Running) -> None:
    assert running.stand.core_differences() == []


def test_no_fatal_error_in_the_log(running: Running) -> None:
    log = running.stand.logs("osticket")
    assert "POST /api/tickets.json" in log
    bad = ("PHP Fatal", "PHP Parse error", "Uncaught ", "Segmentation fault")
    assert [line for line in log.splitlines() if any(word in line for word in bad)] == []


def test_the_teardown_leaves_nothing_behind(running: Running) -> None:
    running.stand.down()
    assert running.stand.leftovers() == []
    assert not running.stand.env_file.exists()
