"""Approved replies to customers on a real osTicket; mail goes only to the stand's Mailpit."""

from __future__ import annotations

import hashlib
import time
import unicodedata
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from bridge_client import Answer, Bridge, Run, ago

pytestmark = pytest.mark.osticket_docker
TEXT = "Hello,\n\nplease check <your-host> & try „again“."


def context(
    run: Run, ticket_id: int, key: str | None = None, notes: tuple[int, ...] = ()
) -> Answer:
    path = f"/tickets/{ticket_id}/reply-context"
    return run.bridge.post(path, {"own_notes": list(notes)}, key or run.bridge.keys.action)


def approved(
    run: Run, ticket_id: int, notes: tuple[int, ...] = (), **changes: Any
) -> dict[str, Any]:
    seen = context(run, ticket_id, notes=notes).body
    return {
        "text": TEXT,
        "recipient_id": seen["recipient_id"],
        "thread_id": seen["thread_id"],
        "after_entry_id": seen["after_entry_id"],
        "expected_version": seen["version_token"],
        "expected_context": seen["context_token"],
        "own_notes": list(notes),
        "not_after": ago(minutes=-10),
        "test_only": True,
        "correlation_id": "AIB1-20261223-reply",
    } | changes


def send(run: Run, ticket_id: int, body: dict[str, Any]) -> Answer:
    return run.bridge.post(f"/tickets/{ticket_id}/replies", body, run.bridge.keys.action)


def match_hash(text: str) -> str:
    """The rule of the contract, as the framework's ``reply_match_hash`` has it."""
    plain = " ".join(unicodedata.normalize("NFC", text).split())
    return hashlib.sha256(plain.encode()).hexdigest()


def lookup(run: Run, ticket_id: int, body: dict[str, Any]) -> Any:
    asked = {name: body[name] for name in ("thread_id", "after_entry_id")}
    asked["match_hash"] = match_hash(body["text"])
    path = f"/tickets/{ticket_id}/replies/lookup"
    return run.bridge.post(path, asked, run.bridge.keys.action).body["reply"]


def test_replies_are_off_after_installation(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket()
    try:
        for settings in ({}, {"customer_replies": True}, {"hold_field": "on_hold"}):
            bridge.setup(**settings)
            assert context(run, ticket_id).error == (403, "FEATURE_DISABLED", [])
        bridge.setup(customer_replies=True, hold_field="no_such_field")
        assert context(run, ticket_id).error[1] == "FEATURE_DISABLED"
    finally:
        bridge.setup()


def test_the_same_context_for_both_keys_but_names_only_for_one(
    run: Run, switched_on: Bridge
) -> None:
    ticket_id = run.ticket()
    seen = context(run, ticket_id).body
    prepared = context(run, ticket_id, switched_on.keys.reading).body
    assert set(prepared.pop("display").values()) == {""}
    display = seen.pop("display")
    assert prepared == seen
    assert display["recipient"] == f"Test Customer <{run.email()}>"
    assert "@" in display["sender"]
    assert run.detail(ticket_id)["ticket"]["number"] in display["subject"]
    assert seen["test_mode"] is True


def test_outside_test_mode_a_test_reply_is_refused(run: Run, switched_on: Bridge) -> None:
    ticket_id = run.ticket()
    body = approved(run, ticket_id, test_only=True)
    conf = "/etc/apache2/conf-enabled/zz-no-test-mode.conf"
    try:
        reload_apache(switched_on, f"echo 'SetEnv OSTICKET_TEST_MODE 0' > {conf}")
        assert context(run, ticket_id).body["test_mode"] is False
        assert switched_on.call("GET", "/__test__/health", switched_on._test_key).status == 404
        assert send(run, ticket_id, body).error == (403, "FEATURE_DISABLED", [])
    finally:
        reload_apache(switched_on, f"rm -f {conf}")
    assert context(run, ticket_id).body["test_mode"] is True
    assert switched_on.mails(run.email()) == []


def reload_apache(bridge: Bridge, change: str) -> None:
    """Changes the configuration and waits until every process with the old one has ended: until
    then some answers still come from them, also after the first new ones."""
    script = (
        "old=$(cat /proc/1/task/1/children); " + change + " && apachectl graceful || exit 1;"
        " for p in $old; do while [ -d /proc/$p ]; do sleep 0.1; done; done"
    )
    bridge.stand.exec("osticket", "sh", "-c", script)


def test_a_reply_is_sent_once_and_looks_as_approved(run: Run, switched_on: Bridge) -> None:
    ticket_id = run.ticket()
    display = context(run, ticket_id).body["display"]
    body = approved(run, ticket_id)
    assert lookup(run, ticket_id, body) is None
    answer = send(run, ticket_id, body)
    assert answer.status == 201, answer.body
    sent = answer.body
    assert (sent["delivery"], sent["crossed"], sent["text_changed"]) == ("unknown", False, False)
    assert (sent["already_existed"], sent["new_version"]) == (False, run.version(ticket_id))

    again = send(run, ticket_id, body)
    assert (again.status, again.body["already_existed"]) == (200, True)
    found = lookup(run, ticket_id, body)
    assert again.body["entry_id"] == found["entry_id"] == sent["entry_id"]

    mails = switched_on.mails(run.email())
    assert len(mails) == 1
    assert mails[0]["Subject"] == display["subject"]
    name, address = display["sender"].rstrip(">").split(" <")
    assert (mails[0]["From"]["Name"], mails[0]["From"]["Address"]) == (name, address)
    assert [to["Address"] for to in mails[0]["To"]] == [run.email()]
    assert not mails[0]["Cc"]
    assert not mails[0]["Bcc"]
    for part in ("Hello,", "please check <your-host> & try „again“."):
        assert part in switched_on.mail_text(mails[0]["ID"])

    detail = run.detail(ticket_id)
    entry = detail["entries"][-1]
    assert (entry["kind"], entry["is_bot"], entry["body"]) == ("staff", True, TEXT)
    ticket = detail["ticket"]
    assert (ticket["state"], ticket["staff_id"], ticket["is_answered"]) == ("open", None, True)


def test_own_notes_do_not_make_an_approval_old(run: Run, switched_on: Bridge) -> None:
    ticket_id = run.ticket()
    first = context(run, ticket_id).body
    note = run.note(ticket_id, "reply prepared", "AIB1-prepared").body["note_id"]
    after = context(run, ticket_id, notes=(note,)).body
    assert after["context_token"] == first["context_token"]
    assert after["after_entry_id"] == first["after_entry_id"]
    assert after["version_token"] != first["version_token"]
    assert context(run, ticket_id).body["context_token"] != first["context_token"]
    foreign = run.answer(ticket_id, "a customer's message is never an own note")
    assert (
        context(run, ticket_id, notes=(note, foreign)).body["context_token"]
        != first["context_token"]
    )


def test_anything_that_changed_after_the_approval_stops_the_reply(
    run: Run, switched_on: Bridge
) -> None:
    query = switched_on.stand.query
    ticket_id = run.ticket()
    user = run.detail(ticket_id)["customer"]["user_id"]
    changes: dict[str, Callable[[], object]] = {
        "a new message": lambda: run.answer(ticket_id, "solved, thank you"),
        "another address": lambda: query(
            f"UPDATE ost_user_email SET address = '{run.email('other')}' WHERE user_id = {user:d}"  # noqa: S608
        ),
        "another subject": lambda: query(
            "UPDATE ost_form_entry_values v JOIN ost_form_entry e ON e.id = v.entry_id"  # noqa: S608
            " JOIN ost_form_field f ON f.id = v.field_id SET v.value = 'Changed'"
            f" WHERE f.name = 'subject' AND e.object_type = 'T' AND e.object_id = {ticket_id:d}"
        ),
        "another sender": lambda: query("UPDATE ost_email SET name = CONCAT(name, ' 2')"),
    }
    for what, happen in changes.items():
        body = approved(run, ticket_id)
        happen()
        refused = send(run, ticket_id, body)
        assert (refused.error[1], refused.body["stored"]) == ("STALE_CONTEXT", "no"), what
    assert switched_on.mails(run.email()) == switched_on.mails(run.email("other")) == []
    for name in ("recipient_id", "thread_id", "after_entry_id"):
        body = approved(run, ticket_id) | {name: 1}
        assert send(run, ticket_id, body).error[1] == "STALE_CONTEXT"


def test_a_reply_is_not_possible(run: Run, switched_on: Bridge) -> None:
    query = switched_on.stand.query
    closed, archived = run.ticket(status_id=3), run.ticket(status_id=4)
    locked, shared = run.ticket(), run.ticket()
    run.act(locked, "lock")
    run.act(shared, "add_collaborator", email=run.email("second"))
    for ticket_id, reason in (
        (closed, "ticket_closed"),
        (archived, "ticket_archived"),
        (locked, "locked"),
        (shared, "additional_recipients"),
    ):
        for key in (switched_on.keys.action, switched_on.keys.reading):
            refused = context(run, ticket_id, key)
            assert refused.error == (409, "REPLY_NOT_POSSIBLE", [reason])
    ticket_id = run.ticket(customer={"email": run.email("banned"), "name": "B"})
    query(
        "INSERT INTO ost_filter_rule (filter_id, what, how, val, isactive, notes, created, updated)"  # noqa: S608
        f" SELECT id, 'email', 'equal', '{run.email('banned')}', 1, '', NOW(), NOW()"
        " FROM ost_filter WHERE name = 'SYSTEM BAN LIST'"
    )
    assert context(run, ticket_id).error[2] == ["recipient_blocked"]
    query(f"DELETE FROM ost_filter_rule WHERE val = '{run.email('banned')}'")  # noqa: S608
    run.act(locked, "unlock")


def test_hold_time_limit_and_characters(run: Run, switched_on: Bridge) -> None:
    ticket_id = run.ticket(fields={"on_hold": "1"})
    assert context(run, ticket_id).body["is_on_hold"] is True
    assert send(run, ticket_id, approved(run, ticket_id)).error[2] == ["on_hold"]
    free = run.ticket()
    late = approved(run, free, not_after=ago(seconds=5))
    assert send(run, free, late).error[2] == ["approval_expired"]
    emoji = send(run, free, approved(run, free, text="Thanks \U0001f600 ©"))
    assert emoji.error == (422, "TEXT_NOT_STORABLE", ["U+1F600", "U+00A9"])
    assert switched_on.mails(run.email()) == []


def test_a_message_that_crosses_is_reported(run: Run, switched_on: Bridge) -> None:
    ticket_id = run.ticket()
    body = approved(run, ticket_id)
    assert send(run, ticket_id, body).status == 201
    run.answer(ticket_id, "one more thing")
    assert send(run, ticket_id, body).body["crossed"] is True
    time.sleep(1)
    assert len(switched_on.mails(run.email())) == 1


def test_without_the_right_to_reply(run: Run, switched_on: Bridge) -> None:
    ticket_id = run.ticket()
    try:
        switched_on.stand.query(
            "UPDATE ost_role SET permissions = '{\"ticket.close\":1}' WHERE name = 'Stand bot'"
        )
        assert context(run, ticket_id).error[2] == ["no_permission"]
    finally:
        switched_on.setup()


@pytest.mark.parametrize(
    "text",
    [
        "one\r\ntwo\rthree\n\n\n\nfour",
        "  \ttab\tand   spaces \n \n",
        "no\u00a0break, thin\u2009space, wide\u3000space, line\u2028end, joined\u200bword\u180eend",
        "Größe, naïve, Ελλάδα, Привет, 中文, 한국어, שלום, مرحبا",
        "quotes “a” „b“ ‚c‘ ’d’ ‹e› – — … → ½ € ™ №",
        "<b>&amp; &lt;x&gt; {ticket.number} </div> <script>alert(1)</script> [ref:AIB1-none-1]",
        "https://example.test/?a=1&b=%7Bid%7D#c, 9 %, a@b.test, C:\\temp\\new, 'x' \"y\" `z`",
        "ﬁ ligature, ⅷ, ㎏, ａｂｃ, \u200eleft\u200f right",
    ],
)
def test_the_hash_of_the_client_finds_the_reply(run: Run, switched_on: Bridge, text: str) -> None:
    ticket_id = run.ticket()
    body = approved(run, ticket_id, text=text)
    sent = send(run, ticket_id, body)
    assert sent.status == 201, sent.body
    assert sent.body["text_changed"] is False
    found = lookup(run, ticket_id, body)
    assert found is not None
    assert found["entry_id"] == sent.body["entry_id"]
    assert send(run, ticket_id, body).body["already_existed"] is True
    mails = switched_on.mails(run.email())
    assert len(mails) == 1
    mailed = switched_on.mail_text(mails[0]["ID"])
    assert "".join(text.split()) in "".join(mailed.split()), mailed


@pytest.mark.parametrize(
    ("text", "code"), [("Gru\u0308\u00dfe", "U+0308"), ("10 k\u2126", "U+2126")]
)
def test_accents_in_two_parts(run: Run, switched_on: Bridge, text: str, code: str) -> None:
    """Either the bridge can normalise like the client, or it refuses before anything is sent."""
    ticket_id = run.ticket()
    body = approved(run, ticket_id, text=text)
    answer = send(run, ticket_id, body)
    if "intl_missing" in switched_on.get("/health").body["warnings"]:
        assert answer.error == (422, "TEXT_NOT_STORABLE", [code])
        assert answer.body["stored"] == "no"
        assert switched_on.mails(run.email()) == []
    else:
        assert answer.status == 201
        assert lookup(run, ticket_id, body)["entry_id"] == answer.body["entry_id"]


def test_emoji_are_refused_before_sending(run: Run, switched_on: Bridge) -> None:
    ticket_id = run.ticket()
    text = "ok \u2705 \U0001f468\u200d\U0001f4bb so\u00adft"
    refused = send(run, ticket_id, approved(run, ticket_id, text=text))
    names = ["U+2705", "U+1F468", "U+1F4BB", "U+00AD"]
    assert refused.error == (422, "TEXT_NOT_STORABLE", names)
    assert len(run.detail(ticket_id)["entries"]) == 1
    assert switched_on.mails(run.email()) == []


@pytest.mark.parametrize("name", ["%{signature}", "%{company.name}", "%%7Bticket.number%7D"])
def test_template_variables_are_refused(run: Run, switched_on: Bridge, name: str) -> None:
    """osTicket would put its own text into the mail, which nobody approved."""
    ticket_id = run.ticket()
    refused = send(run, ticket_id, approved(run, ticket_id, text=f"Your number: {name}."))
    assert refused.error == (422, "TEXT_NOT_STORABLE", ["%{"])
    assert refused.body["stored"] == "no"
    assert switched_on.mails(run.email()) == []
    assert run.note(ticket_id, f"variable {name}", "AIB1-variable").body["text_changed"] is False


def test_parallel_requests_send_one_reply(run: Run, switched_on: Bridge) -> None:
    ticket_id = run.ticket()
    body = approved(run, ticket_id)
    with ThreadPoolExecutor(4) as pool:
        jobs = [pool.submit(send, run, ticket_id, body) for _ in range(5)]
        answers = [job.result() for job in jobs]
    assert sorted(a.status for a in answers) == [200, 200, 200, 200, 201]
    assert len({a.body["entry_id"] for a in answers}) == 1
    assert len(switched_on.mails(run.email())) == 1


def test_a_reply_and_a_note_at_the_same_time(run: Run, switched_on: Bridge) -> None:
    """Whoever is second sees the first one's work and is refused, or both fit in this order."""
    ticket_id = run.ticket()
    body = approved(run, ticket_id)
    with ThreadPoolExecutor(2) as pool:
        reply = pool.submit(send, run, ticket_id, body)
        note = pool.submit(
            run.note, ticket_id, "x", "AIB1-parallel", expected_version=body["expected_version"]
        )
        results = {(reply.result().status, note.result().status)}
    assert results <= {(201, 409), (409, 201)}
    assert len(run.detail(ticket_id)["entries"]) == 2
    assert len(switched_on.mails(run.email())) == (1 if (201, 409) in results else 0)


def test_no_template_and_no_sender(run: Run, switched_on: Bridge) -> None:
    """Without a template osTicket would store the reply and send nothing."""
    ticket_id = run.ticket()
    body = approved(run, ticket_id)
    query = switched_on.stand.query
    for table, column, away, back, reason in (
        ("ost_email_template_group", "tpl_id", "tpl_id + 1000", "tpl_id - 1000", "no_template"),
        ("ost_email", "email", "CONCAT('x ', email)", "SUBSTRING(email, 3)", "no_sender_address"),
    ):
        order = "DESC" if column == "tpl_id" else "ASC"
        query(f"UPDATE {table} SET {column} = {away} ORDER BY {column} {order}")  # noqa: S608
        try:
            assert context(run, ticket_id).error == (409, "REPLY_NOT_POSSIBLE", [reason])
            refused = send(run, ticket_id, body)
            assert (refused.error[2], refused.body["stored"]) == ([reason], "no")
        finally:
            query(f"UPDATE {table} SET {column} = {back} ORDER BY {column}")  # noqa: S608
    assert context(run, ticket_id).body["context_token"] == body["expected_context"]
    assert switched_on.mails(run.email()) == []


def test_a_reply_that_something_else_changed_is_reported(run: Run, switched_on: Bridge) -> None:
    """Another plugin or the database could change the text; a trigger plays that part here."""
    ticket_id = run.ticket()
    switched_on.as_root(
        "CREATE TRIGGER test_change BEFORE INSERT ON ost_thread_entry FOR EACH ROW"
        " SET NEW.body = REPLACE(NEW.body, 'again', 'later')"
    )
    try:
        sent = send(run, ticket_id, approved(run, ticket_id))
    finally:
        switched_on.as_root("DROP TRIGGER test_change")
    assert (sent.status, sent.body["text_changed"]) == (201, True)
    assert "later" in run.detail(ticket_id)["entries"][-1]["body"]


def test_replies_on_a_hidden_ticket(run: Run, switched_on: Bridge) -> None:
    ticket_id = run.ticket()
    body = approved(run, ticket_id)
    hidden = switched_on.ids["hidden_department"]
    switched_on.stand.query(
        f"UPDATE ost_ticket SET dept_id = {hidden:d} WHERE ticket_id = {ticket_id:d}"  # noqa: S608
    )
    asked = {"thread_id": body["thread_id"], "after_entry_id": 1, "match_hash": "0" * 64}
    path = f"/tickets/{ticket_id}/replies/lookup"
    for answer in (
        context(run, ticket_id),
        send(run, ticket_id, body),
        switched_on.post(path, asked, switched_on.keys.action),
    ):
        assert answer.error[:2] == (404, "NOT_FOUND")
    assert switched_on.mails(run.email()) == []
