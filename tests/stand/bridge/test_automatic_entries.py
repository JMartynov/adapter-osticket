"""Entries nobody wrote by hand, on a real osTicket (#38): mails by their headers, and the canned
response that a ticket filter sends."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from bridge_client import Bridge, Run, ago

pytestmark = pytest.mark.osticket_docker

SENDER = "SYSTEM (Canned Reply)"
GERMAN = "SYSTEM (Vorlage)"  # made up for this test, not osTicket's own translation
LANGUAGE_FILE = "include/i18n/de/LC_MESSAGES/messages.mo.php"


def _marks(run: Run, ticket_id: int) -> list[tuple[str, str, bool, str | None]]:
    entries = run.detail(ticket_id)["entries"]
    return [(e["kind"], e["author"]["type"], e["is_auto_reply"], e["auto_kind"]) for e in entries]


@contextmanager
def _filter(run: Run, bridge: Bridge) -> Iterator[int]:
    """A ticket filter that answers every new ticket of one customer, see ``_ask``."""
    template = {"key": "t", "title": "Hours", "body": "We open at nine.", "updated_at": ago(days=3)}
    canned = run.seed(templates=[template])["canned:t"]
    query = bridge.stand.query
    query(
        "INSERT INTO ost_filter"  # noqa: S608
        " (execorder, isactive, match_all_rules, target, name, created, updated)"
        f" VALUES (1, 1, 1, 'Any', '{run.id}', NOW(), NOW());"
        " SET @filter = LAST_INSERT_ID();"
        " INSERT INTO ost_filter_rule (filter_id, what, how, val, notes, created, updated)"
        f" VALUES (@filter, 'email', 'equal', '{run.email('asks')}', '', NOW(), NOW());"
        " INSERT INTO ost_filter_action (filter_id, sort, type, configuration, updated)"
        f" VALUES (@filter, 1, 'canned', '{{\"canned_id\":{canned:d}}}', NOW())"
    )
    try:
        yield canned
    finally:
        query(
            "DELETE f, r, a FROM ost_filter f JOIN ost_filter_rule r ON r.filter_id = f.id"  # noqa: S608
            f" JOIN ost_filter_action a ON a.filter_id = f.id WHERE f.name = '{run.id}'"
        )


def _ask(run: Run) -> int:
    return run.ticket(customer={"email": run.email("asks"), "name": "Test Customer"})


def _senders(bridge: Bridge, ticket_id: int) -> list[list[str]]:
    return bridge.stand.query(
        "SELECT e.staff_id, e.poster FROM ost_thread_entry e"  # noqa: S608
        " JOIN ost_thread h ON h.id = e.thread_id"
        f" WHERE h.object_type = 'T' AND h.object_id = {ticket_id:d} AND e.type = 'R' ORDER BY e.id"
    )


def _change_replies(bridge: Bridge, ticket_id: int, values: str) -> None:
    bridge.stand.query(
        "UPDATE ost_thread_entry e JOIN ost_thread h ON h.id = e.thread_id"  # noqa: S608
        f" SET {values} WHERE h.object_type = 'T' AND h.object_id = {ticket_id:d} AND e.type = 'R'"
    )


@pytest.mark.parametrize(
    ("headers", "kind"),
    [
        ("Auto-Submitted: auto-replied", "auto_reply"),
        ("Return-Path: <>\nAuto-Submitted: auto-replied (vacation)", "auto_reply"),
        ("Precedence: bulk\nAuto-Submitted: auto-replied", "auto_reply"),
        ("X-Autorespond: Away", "auto_reply"),
        ("Precedence: auto_reply", "auto_reply"),
        ("Precedence: list\nX-Autoreply: no", "bulk"),
        ("Precedence: bulk\nAuto-Submitted: auto-generated", "bulk"),
        ("X-Precedence: junk", "bulk"),
        ("Auto-Submitted: auto-generated", "other"),
        ("Auto-Submitted: auto-replied\nX-Failed-Recipients: a@example.test", "bounce"),
        ("Return-Path: <>", "bounce"),
        ("Auto-Submitted: no", None),
        ("Precedence: first-class", None),
    ],
)
def test_the_kind_of_a_mail(run: Run, bridge: Bridge, headers: str, kind: str | None) -> None:
    ticket_id = run.ticket()
    entry = run.answer(ticket_id, "Text of the mail")
    lines = f"Subject: Hello\n{headers}\nFrom: {run.email()}\n".replace("\n", "\\n")
    bridge.stand.query(
        "INSERT INTO ost_thread_entry_email (thread_entry_id, mid, headers) VALUES"  # noqa: S608
        f" ({entry:d}, '<{run.id}@example.test>', '{lines}')"
    )
    assert _marks(run, ticket_id)[-1] == ("client", "user", kind is not None, kind)


def test_the_answer_of_a_filter(run: Run, bridge: Bridge) -> None:
    with _filter(run, bridge):
        ticket_id = _ask(run)
        other_id = run.ticket()
    assert _senders(bridge, ticket_id) == [["0", SENDER]]
    assert _marks(run, ticket_id)[1:] == [("staff", "system", False, "canned_response")]
    assert len(_marks(run, other_id)) == 1


def test_a_colleague_opens_the_ticket(run: Run, bridge: Bridge) -> None:
    """osTicket stores the colleague's number, although nobody wrote the answer."""
    with _filter(run, bridge) as canned:
        ticket_id = run.ticket()
        run.act(ticket_id, "canned_reply", template_id=canned)
    assert _senders(bridge, ticket_id) == [[str(bridge.ids["agent"]), SENDER]]
    assert _marks(run, ticket_id)[1:] == [("staff", "staff", False, "canned_response")]


def test_a_reply_of_a_deleted_colleague_is_no_automatic_answer(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket()
    run.act(ticket_id, "reply", text="Please restart it.")
    assert _marks(run, ticket_id)[1:] == [("staff", "staff", False, None)]
    # What Staff::delete does to the entries of the account.
    _change_replies(bridge, ticket_id, "e.staff_id = 0, e.poster = 'Former Colleague'")
    assert _marks(run, ticket_id)[1:] == [("staff", "system", False, "unknown")]


def test_the_sender_in_another_language(run: Run, bridge: Bridge) -> None:
    """osTicket translates it for a person in the panel or portal, not for mails or its API."""
    with _german(bridge), _filter(run, bridge) as canned:
        by_mail = _ask(run)
        assert _senders(bridge, by_mail) == [["0", SENDER]]
        assert _marks(run, by_mail)[1:] == [("staff", "system", False, "canned_response")]
        ticket_id = run.ticket()
        run.act(ticket_id, "canned_reply", template_id=canned)
        assert _senders(bridge, ticket_id) == [[str(bridge.ids["agent"]), GERMAN]]
        assert _marks(run, ticket_id)[1:] == [("staff", "staff", False, "canned_response")]
    # Known limit: without the language it looks like a reply of the person who opened the ticket.
    assert _marks(run, ticket_id)[1:] == [("staff", "staff", False, None)]


@contextmanager
def _german(bridge: Bridge) -> Iterator[None]:
    """A language pack with one made-up line. It adds a folder and changes no file of osTicket."""

    def shell(script: str, *values: str) -> str:
        return bridge.stand.exec("osticket", "sh", "-c", script, "sh", *values)

    def primary(language: str) -> None:
        bridge.stand.query(
            f"UPDATE ost_config SET value = '{language}'"  # noqa: S608
            " WHERE namespace = 'core' AND `key` = 'system_language'"
        )

    content = f"<?php return array('{SENDER}' => '{GERMAN}');\n"
    shell('mkdir -p "$(dirname "$1")" && printf %s "$2" > "$1"', LANGUAGE_FILE, content)
    try:
        primary("de")
        yield
    finally:
        primary("en_US")
        shell("rm -r include/i18n/de")
