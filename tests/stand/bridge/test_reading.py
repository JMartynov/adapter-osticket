"""Reading tickets, changes, attachments, articles and lists from a real osTicket."""

from __future__ import annotations

import base64
import threading
import time
from typing import Any

import pytest
from bridge_client import Bridge, Run, ago

pytestmark = pytest.mark.osticket_docker


def sweep(bridge: Bridge, cursor: str | None = None, **query: Any) -> tuple[list[int], str]:
    """All pages of one sweep: ticket ids and the cursor for the next one."""
    found: list[int] = []
    while True:
        answer = bridge.get("/changes", **({"cursor": cursor} if cursor else {}), **query)
        assert answer.status == 200, answer.body
        found += [item["ticket_id"] for item in answer.body["items"]]
        cursor = answer.body["next_cursor"]
        query.pop("since", None)
        if not answer.body["has_more"]:
            assert cursor
            return found, cursor


def settled_cursor(bridge: Bridge) -> str:
    """Two sweeps later, 11 seconds apart, nothing old is reported any more."""
    _, cursor = sweep(bridge)
    time.sleep(11)
    _, cursor = sweep(bridge, cursor)
    return cursor


def test_a_whole_ticket(bridge: Bridge, run: Run) -> None:
    file = {"filename": "Größe.txt", "mime": "text/plain", "content_base64": "bG9n"}
    screen = file | {"filename": "screen.png", "mime": "image/png"}
    ticket_id = run.ticket(
        subject='Größe & "Farbe" falsch',
        customer={"email": run.email(), "name": "Test Customer", "organization": "Made up"},
        created_at=ago(days=9),
        priority_id=3,
        topic_id=2,
        due_at="2026-12-31T12:00:00Z",
        source="email",
        fields={"product_version": "2026.1", "internal_remark": "Please refund it"},
        field_files={"upload": [screen]},
        entries=[
            {"kind": "client", "body": "a <b>&amp;\n\tb", "created_at": ago(days=9)}
            | {"files": [file]},
            {"kind": "staff", "body": "Which version?", "created_at": ago(days=8)},
            {"kind": "client", "format": "html", "created_at": ago(days=7)}
            | {"body": "<p>one</p><p>two &amp; 1 &lt; 2</p>"},
            {"kind": "internal_note", "body": "Known problem", "created_at": ago(days=6)},
        ],
    )
    detail = run.detail(ticket_id)
    ticket = detail["ticket"]
    assert ticket["subject"] == 'Größe & "Farbe" falsch'
    assert (ticket["state"], ticket["priority_id"], ticket["topic_id"]) == ("open", 3, 2)
    assert (ticket["due_at"], ticket["source"]) == ("2026-12-31T12:00:00Z", "email")
    assert ticket["is_on_hold"] is None
    assert (ticket["custom_fields"], ticket["fields_omitted"]) == ({"product_version": "2026.1"}, 1)
    assert [f["filename"] for f in ticket["form_attachments"]] == ["screen.png"]
    assert ticket["created_at"][:10] == ago(days=9)[:10]
    assert detail["customer"]["organization_id"]
    entries = detail["entries"]
    assert [e["kind"] for e in entries] == ["client", "staff", "client", "internal_note"]
    assert [e["body"] for e in entries] == [
        "a <b>&amp;\n\tb",
        "Which version?",
        "one\n\ntwo & 1 < 2",
        "Known problem",
    ]
    assert [e["author"]["type"] for e in entries] == ["user", "staff", "user", "staff"]
    assert not any(e["is_bot"] for e in entries)
    assert "Test Customer" not in str(detail)
    assert run.id not in str(detail["customer"])
    for attachment in (entries[0]["attachments"][0], ticket["form_attachments"][0]):
        answer = bridge.get(f"/attachments/{attachment['attachment_id']}")
        assert (answer.content, answer.headers["content-disposition"]) == (b"log", "attachment")
        assert answer.headers["content-length"] == "3"


def test_a_file_is_only_read_through_its_own_place(run: Run, bridge: Bridge) -> None:
    """osTicket does not keep the keys of form files unique: the saved answer must name the file."""
    names = ("a.txt", "b.txt", "c.txt")
    own, other, sent = (
        {
            "filename": n,
            "mime": "text/plain",
            "content_base64": base64.b64encode(n.encode()).decode(),
        }
        for n in names
    )
    ticket_id = run.ticket(field_files={"upload": [own]})
    run.answer(ticket_id, "see file", files=[other, sent])
    detail = run.detail(ticket_id)
    form = detail["ticket"]["form_attachments"][0]["attachment_id"]
    entry = detail["entries"][1]
    first, second = (a["attachment_id"] for a in entry["attachments"])

    def status_after(change: str, back: str) -> int:
        try:
            bridge.stand.query(change)
            return bridge.get(f"/attachments/{first if 'entry' in change else form}").status
        finally:
            bridge.stand.query(back)

    query = bridge.stand.query
    table = "ost_attachment"
    file, key = query(f"SELECT file_id, object_id FROM {table} WHERE id = {form:d}")[0]  # noqa: S608
    foreign = query(f"SELECT file_id FROM {table} WHERE id = {second:d}")[0][0]  # noqa: S608
    set_form = f"UPDATE {table} SET {{}} WHERE id = {form:d}"  # noqa: S608
    set_entry = f"UPDATE ost_thread_entry SET flags = flags {{}} WHERE id = {entry['entry_id']:d}"  # noqa: S608
    cases = [
        (set_form.format(f"file_id = {foreign}"), set_form.format(f"file_id = {file}")),
        (set_form.format("object_id = object_id + 1"), set_form.format(f"object_id = {key}")),
        (set_entry.format("| 4"), set_entry.format("& ~4")),
    ]
    assert [status_after(*case) for case in cases] == [404, 404, 404]
    for attachment, content in ((form, b"a.txt"), (first, b"b.txt")):
        assert bridge.get(f"/attachments/{attachment}").content == content


def test_a_ticket_marked_as_deleted_does_not_exist(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket()
    status = "UPDATE ost_ticket SET status_id = {} WHERE ticket_id = {}"
    deleted = "(SELECT id FROM ost_ticket_status WHERE state = 'deleted' LIMIT 1)"
    try:
        bridge.stand.query(status.format(deleted, ticket_id))
        assert bridge.get(f"/tickets/{ticket_id}").error == (404, "NOT_FOUND", [])
    finally:
        bridge.stand.query(status.format(1, ticket_id))


def test_pages_of_a_long_thread(run: Run, bridge: Bridge) -> None:
    entries = [
        {"kind": "client", "body": f"message {n}", "created_at": ago(days=5, minutes=-n)}
        for n in range(7)
    ]
    ticket_id = run.ticket(entries=entries)
    page = run.detail(ticket_id, limit=3)
    assert page["older_entries_omitted"] == 4
    found, more = page["entries"], True
    while more:
        older = bridge.get(f"/tickets/{ticket_id}/entries", before=found[0]["entry_id"], limit=3)
        found, more = older.body["entries"] + found, older.body["has_more"]
    assert [e["body"] for e in found] == [e["body"] for e in entries]


def test_a_very_long_message_is_read_from_its_file_and_cut(run: Run) -> None:
    ticket_id = run.ticket()
    run.answer(ticket_id, "ä" * 70_000)
    run.answer(ticket_id, "b" * 100_001)
    middle, last = run.detail(ticket_id)["entries"][1:]
    assert (middle["body"], middle["body_truncated"]) == ("ä" * 70_000, False)
    assert (last["body"], last["body_truncated"]) == ("b" * 100_000, True)
    assert middle["attachments"] == last["attachments"] == []


def test_a_long_message_without_its_file_is_marked_as_cut(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket()
    whole, broken, lost = (run.answer(ticket_id, letter * 70_000) for letter in "xyz")
    files = "ost_attachment a JOIN ost_file f ON f.id = a.file_id"
    bridge.stand.query(
        f"DELETE c FROM ost_file_chunk c JOIN {files} ON c.file_id = f.id"  # noqa: S608
        f" WHERE a.type = 'H' AND a.object_id = {broken:d}"
    )
    bridge.stand.query(
        f"DELETE a FROM ost_attachment a WHERE a.type = 'H' AND a.object_id = {lost:d}"
    )  # noqa: S608
    found = {e["entry_id"]: e for e in run.detail(ticket_id)["entries"]}
    assert (len(found[whole]["body"]), found[whole]["body_truncated"]) == (70_000, False)
    for entry in (broken, lost):
        assert (found[entry]["body"], found[entry]["body_truncated"]) == ("", True)


def test_an_inline_text_file_of_a_short_message_is_listed(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket()
    log = {"filename": "log.txt", "mime": "text/plain"}
    log["content_base64"] = base64.b64encode(b"error 7").decode()
    entry = run.answer(ticket_id, "See the file", files=[log])
    listed = run.detail(ticket_id)["entries"][-1]["attachments"][0]
    bridge.stand.query(
        f"UPDATE ost_attachment SET inline = 1 WHERE type = 'H' AND object_id = {entry:d}"  # noqa: S608
    )
    assert run.detail(ticket_id)["entries"][-1]["attachments"] == [listed]
    answer = bridge.get(f"/attachments/{listed['attachment_id']}")
    assert (answer.status, len(answer.content)) == (200, listed["size_bytes"])


def test_an_answer_stays_near_one_megabyte(run: Run) -> None:
    ticket_id = run.ticket()
    for _ in range(12):
        run.answer(ticket_id, "c" * 99_000)
    page = run.detail(ticket_id, limit=100)
    assert 5 <= len(page["entries"]) <= 10
    assert len(page["entries"]) + page["older_entries_omitted"] == 13


def test_too_large_attachments_are_refused(run: Run, bridge: Bridge) -> None:
    large = base64.b64encode(b"x" * 700_000).decode()
    files = [{"filename": "large.bin", "mime": "application/x-test", "content_base64": large}]
    ticket_id = run.ticket()
    run.answer(ticket_id, "see file", files=files)
    attachment = run.detail(ticket_id)["entries"][1]["attachments"][0]
    assert len(bridge.get(f"/attachments/{attachment['attachment_id']}").content) == 700_000
    try:
        bridge.stand.query(
            "UPDATE ost_file f JOIN ost_attachment a ON a.file_id = f.id SET f.size = 1048577"  # noqa: S608
            f" WHERE a.id = {attachment['attachment_id']:d}"
        )
        answer = bridge.get(f"/attachments/{attachment['attachment_id']}")
        assert answer.error[:2] == (413, "PAYLOAD_TOO_LARGE")
    finally:
        bridge.stand.query("UPDATE ost_file SET size = 700000 WHERE size = 1048577")


def test_hold_vip_and_customer_facts(run: Run, bridge: Bridge) -> None:
    try:
        bridge.setup(hold_field="on_hold", vip_field="vip")
        first = run.ticket(fields={"on_hold": "1"})
        detail = run.detail(first)
        assert detail["ticket"]["is_on_hold"] is True
        assert detail["customer"]["is_vip"] is False
        user = detail["customer"]["user_id"]
        for name, value in (("vip", "1"), ("region", "EU")):
            bridge.stand.query(
                "REPLACE INTO ost_form_entry_values (entry_id, field_id, value)"  # noqa: S608
                " SELECT e.id, f.id, '" + value + "' FROM ost_form_entry e JOIN ost_form_field f"
                f" ON f.form_id = e.form_id WHERE e.object_type = 'U' AND e.object_id = {user:d}"
                f" AND f.name = '{name}'"
            )
        customer = run.detail(first)["customer"]
        assert (customer["is_vip"], customer["facts"]) == (True, {"region": "EU"})
    finally:
        bridge.setup()


def test_history_and_number(run: Run, bridge: Bridge) -> None:
    def customer(name: str) -> dict[str, str]:
        return {"email": run.email(name), "name": "Test", "organization": "Made up"}

    hidden = bridge.ids["hidden_department"]
    now = run.ticket(customer=customer("a"))
    older = run.ticket(
        customer=customer("a"), subject="Older", created_at=ago(days=50), status_id=3
    )
    colleague = run.ticket(customer=customer("b"), subject="Colleague")
    run.ticket(customer=customer("a"), subject="Hidden", department_id=hidden)
    items = bridge.get(f"/tickets/{now}/history").body["items"]
    assert [i["ticket_id"] for i in items] == [older, colleague]
    assert [i["same_customer"] for i in items] == [True, False]
    assert items[0]["state"] == "closed"
    first = bridge.get(f"/tickets/{now}/history", limit=1).body
    assert (len(first["items"]), first["has_more"]) == (1, True)
    number = run.detail(now)["ticket"]["number"]
    assert [i["ticket_id"] for i in bridge.get("/tickets", number=number).body["items"]] == [now]


def test_events(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket()
    run.act(ticket_id, "assign")
    run.act(ticket_id, "close")
    run.act(ticket_id, "reopen")
    events = bridge.get(f"/tickets/{ticket_id}/events").body["events"]
    agent = bridge.ids["agent"]
    kinds = {e["name"]: (e["type"], e["field"], e["new_value"], e["actor"]) for e in events}
    assert kinds["assigned"][:3] == ("assignment_change", "staff", str(agent))
    assert kinds["closed"][:3] == ("status_change", "status", "3")
    assert kinds["closed"][3] == {"type": "staff", "id": agent}
    assert kinds["reopened"][0] == "status_change"
    later = bridge.get(f"/tickets/{ticket_id}/events", after=events[0]["event_id"], limit=1).body
    assert (later["events"], later["has_more"]) == ([events[1]], len(events) > 2)


def test_what_osticket_records_about_a_status(run: Run, switched_on: Bridge) -> None:
    """The new status except for "reopened", and never the old one."""
    query = switched_on.stand.query
    query(
        "INSERT INTO ost_ticket_status"
        " (name, state, mode, flags, sort, properties, created, updated)"
        " SELECT 'Test waiting', state, mode, flags, 9, properties, NOW(), NOW()"
        " FROM ost_ticket_status WHERE id = 1"
    )
    waiting = int(query("SELECT id FROM ost_ticket_status WHERE name = 'Test waiting'")[0][0])
    try:
        ticket_id = run.ticket()
        for status in (waiting, 3, 1):
            ticket = run.detail(ticket_id)["ticket"]
            body = {
                "mode": "apply",
                "expected_version": ticket["version_token"],
                "correlation_id": "AIB1-status-events",
                "set": {"status_id": status},
                "expected_from": {"status_id": ticket["status_id"]},
                "not_after": ago(minutes=-10),
            }
            key = switched_on.keys.action
            assert switched_on.post(f"/tickets/{ticket_id}/metadata", body, key).status == 200
        events = switched_on.get(f"/tickets/{ticket_id}/events").body["events"]
        found = [(e["name"], e["old_value"], e["new_value"]) for e in events if e["is_bot"]]
        assert found == [
            ("edited", None, str(waiting)),
            ("closed", None, "3"),
            ("reopened", None, None),
        ]
        assert {e["type"] for e in events if e["is_bot"]} == {"status_change"}
    finally:
        query(f"DELETE FROM ost_ticket_status WHERE id = {waiting:d}")  # noqa: S608


def test_an_edited_entry_has_a_new_id_and_the_old_one_is_gone(run: Run) -> None:
    ticket_id = run.ticket()
    first = run.act(ticket_id, "reply", text="first text")
    before = run.version(ticket_id)
    second = run.act(ticket_id, "edit_entry", entry_id=first, text="second text")
    entry = run.detail(ticket_id)["entries"][-1]
    assert (entry["entry_id"], entry["body"]) == (second, "second text")
    assert first != second
    assert run.version(ticket_id) != before


@pytest.mark.parametrize("merge_type", ["combine", "separate"])
def test_merged_tickets(run: Run, bridge: Bridge, merge_type: str) -> None:
    parent = run.ticket(subject="Parent")
    child = run.ticket("from the child", customer={"email": run.email("b"), "name": "B"})
    note = run.note(child, "before the merge", "AIB1-before-merge").body
    run.act(child, "merge_into", other_ticket_id=parent, merge_type=merge_type)
    main, moved = run.detail(parent), run.detail(child)
    assert main["ticket"]["related"] == [{"ticket_id": child, "relation": "merged_from"}]
    assert moved["ticket"]["related"] == [{"ticket_id": parent, "relation": "merged_into"}]
    assert (moved["ticket"]["state"], moved["entries"]) == ("closed", [])
    origins = {e["body"]: e["origin_ticket_id"] for e in main["entries"]}
    assert origins["from the child"] == child
    assert origins["It does not work."] is None
    assert main["ticket"]["collaborator_count"] == 1
    marks = bridge.get(f"/tickets/{parent}/note-marks").body["notes"]
    assert [m["note_id"] for m in marks] == [note["note_id"]]
    refused = run.note(child, "x", "AIB1-after-merge")
    assert refused.error == (409, "ACTION_NOT_POSSIBLE", ["ticket_merged"])


def test_linked_and_hidden_related_tickets(run: Run, bridge: Bridge) -> None:
    first = run.ticket(subject="First")
    second = run.ticket(subject="Second")
    run.act(second, "link", other_ticket_id=first)
    assert run.detail(first)["ticket"]["related"] == [{"ticket_id": second, "relation": "linked"}]
    assert run.detail(second)["ticket"]["related"] == [{"ticket_id": first, "relation": "linked"}]
    hidden = bridge.ids["hidden_department"]
    bridge.stand.query(f"UPDATE ost_ticket SET dept_id = {hidden:d} WHERE ticket_id = {first:d}")  # noqa: S608
    ticket = run.detail(second)["ticket"]
    assert (ticket["related"], ticket["related_omitted"]) == ([], 0)


def _fill_field_without_a_name(bridge: Bridge, ticket_id: int) -> None:
    """osTicket asks for a name only if a field is required, so such fields are normal."""
    bridge.stand.query(
        "REPLACE INTO ost_form_entry_values (entry_id, field_id, value)"  # noqa: S608
        " SELECT e.id, f.id, 'Please refund it' FROM ost_form_entry e"
        " JOIN ost_form_field f ON f.form_id = e.form_id WHERE e.object_type = 'T'"
        f" AND e.object_id = {ticket_id:d} AND f.label = 'Field without a name'"
    )


@pytest.mark.parametrize("hold_field", ["", "on_hold"])
def test_a_field_without_a_name_is_counted(run: Run, bridge: Bridge, hold_field: str) -> None:
    ticket_id = run.ticket(fields={"product_version": "2026.1"})
    try:
        bridge.setup(hold_field=hold_field)
        assert run.detail(ticket_id)["ticket"]["fields_omitted"] == 0
        _fill_field_without_a_name(bridge, ticket_id)
        ticket = run.detail(ticket_id)["ticket"]
    finally:
        bridge.setup()
    assert ticket["custom_fields"] == {"product_version": "2026.1"}
    assert ticket["fields_omitted"] == 1


def _set_type(bridge: Bridge, name: str, kind: str) -> None:
    bridge.stand.query(f"UPDATE ost_form_field SET type = '{kind}' WHERE name = '{name}'")  # noqa: S608


def test_a_password_field_is_counted_also_when_it_is_named(run: Run, bridge: Bridge) -> None:
    """The bridge never sends it, whatever the setting says. osTicket's own forms have no such type,
    only another plugin can add it, so no ticket can be made on the stand while the field has it."""
    ticket_id = run.ticket(fields={"internal_remark": "made-up"})
    try:
        bridge.setup(custom_fields="product_version, internal_remark")
        _set_type(bridge, "internal_remark", "password")
        ticket = run.detail(ticket_id)["ticket"]
    finally:
        _set_type(bridge, "internal_remark", "text")
        bridge.setup()
    assert (ticket["custom_fields"], ticket["fields_omitted"]) == ({}, 1)


def test_an_automatic_reply_is_marked(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket()
    entry = run.answer(ticket_id, "I am out of office")
    bridge.stand.query(
        "INSERT INTO ost_thread_entry_email (thread_entry_id, mid, headers) VALUES"  # noqa: S608
        f" ({entry:d}, '<{run.id}@example.test>',"
        " 'Subject: Away\\nAuto-Submitted: auto-replied\\n')"
    )
    assert [e["is_auto_reply"] for e in run.detail(ticket_id)["entries"]] == [False, True]


def test_articles_and_templates(run: Run, bridge: Bridge) -> None:
    def article(key: str, visibility: str) -> dict[str, str]:
        return {"key": key, "question": f"{key}?", "answer": "<p>a</p><p>b</p>"} | {
            "visibility": visibility,
            "updated_at": ago(days=3),
        }

    template = {"key": "t", "title": "Ask", "body": "Hi %{recipient.name}<br>log?"}
    ids = run.seed(
        knowledge=[article("open", "public"), article("inner", "internal")],
        templates=[template | {"updated_at": ago(days=3)}],
    )
    first = bridge.get("/knowledge", after=ids["faq:open"] - 1, limit=1).body
    assert first["has_more"] is True
    assert (first["items"][0]["visibility"], first["items"][0]["answer"]) == ("public", "a\n\nb")
    second = bridge.get("/knowledge", after=ids["faq:open"]).body["items"]
    assert [(i["faq_id"], i["visibility"]) for i in second] == [(ids["faq:inner"], "internal")]
    assert bridge.get("/knowledge", since=ago(days=1)).body["items"] == []
    found = bridge.get("/templates", after=ids["canned:t"] - 1).body["items"]
    assert [i["body"] for i in found] == ["Hi %{recipient.name}\nlog?"]


def test_the_directory_has_ids_but_no_people(bridge: Bridge) -> None:
    directory = bridge.get("/directory").body
    assert {s["state"] for s in directory["statuses"]} <= {"open", "closed", "archived"}
    access = {a["staff_id"]: a["department_ids"] for a in directory["staff_access"]}
    assert access[bridge.ids["bot"]] == [1, bridge.ids["open_department"]]
    assert "standbot" not in str(directory).lower()


def test_changes_are_reported_until_nothing_is_new(run: Run, bridge: Bridge) -> None:
    ids = [run.ticket(subject=f"Ticket {n}") for n in range(3)]
    everything, _ = sweep(bridge, limit=1)
    assert everything == sorted(everything)
    assert set(ids) <= set(everything)
    cursor = settled_cursor(bridge)
    assert sweep(bridge, cursor)[0] == []
    run.note(ids[1], "a note does not change osTicket's own time", "AIB1-changes")
    run.answer(ids[2], "one more message")
    # The same position again gives the same tickets: nothing is lost if an answer is.
    assert sweep(bridge, cursor)[0] == ids[1:]
    found, following = sweep(bridge, cursor, limit=1)
    assert found == ids[1:]
    assert sweep(bridge, following)[0] == ids[1:], "the last seconds are read twice"


def test_a_change_that_appears_late_is_not_lost(run: Run, bridge: Bridge) -> None:
    """An entry gets its id first and becomes visible later, after an entry with a higher id."""
    slow, quick = run.ticket(subject="Slow"), run.ticket(subject="Quick")
    cursor = settled_cursor(bridge)
    thread = bridge.stand.query(
        f"SELECT id FROM ost_thread WHERE object_type = 'T' AND object_id = {slow:d}"  # noqa: S608
    )[0][0]
    insert = (
        "BEGIN; INSERT INTO ost_thread_entry (thread_id, type, body, format, created, updated)"  # noqa: S608
        f" VALUES ({int(thread):d}, 'N', 'late', 'text', NOW(), NOW()); SELECT SLEEP(5); COMMIT;"
    )
    writer = threading.Thread(target=bridge.stand.query, args=(insert,))
    writer.start()
    time.sleep(2)
    run.note(quick, "quick", "AIB1-quick-note")
    found, cursor = sweep(bridge, cursor)
    assert found == [quick]
    writer.join()
    assert slow in sweep(bridge, cursor)[0]


def test_changes_since_a_time_and_after_a_restore(run: Run, bridge: Bridge) -> None:
    old = run.ticket()
    assert old in sweep(bridge, since=ago(days=3650))[0]
    assert old in sweep(bridge, since=ago(minutes=5))[0], "an update after that time counts"
    _, cursor = sweep(bridge)
    assert bridge.get("/changes", cursor=cursor, since=ago(days=1)).error[1] == "VALIDATION_ERROR"
    assert bridge.get("/changes", cursor="abc").error[1] == "VALIDATION_ERROR"
    future = base64.urlsafe_b64encode(b'{"v":1,"f":[99999999,1,1],"n":[0,0,0],"a":0}').decode()
    assert old in sweep(bridge, future.rstrip("="))[0]


def test_reading_changes_nothing(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket()

    def checksums() -> list[list[str]]:
        tables = "ost_ticket, ost_thread, ost_thread_entry, ost_thread_event, ost_form_entry_values"
        return bridge.stand.query(f"CHECKSUM TABLE {tables}, ost_file, ost_lock, ost_user")

    before = checksums()
    for rest in ("", "/entries", "/version", "/events", "/note-marks", "/history"):
        assert bridge.get(f"/tickets/{ticket_id}{rest}").status == 200
    for path in ("/changes", "/knowledge", "/templates", "/directory", "/health"):
        assert bridge.get(path).status == 200
    assert checksums() == before


def test_the_log_has_ids_but_no_contents(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket("a very special sentence")
    answer = bridge.call("GET", f"/tickets/{ticket_id}", headers={"X-Request-Id": f"req-{run.id}"})
    assert answer.headers["x-request-id"] == f"req-{run.id}"
    log = bridge.stand.logs("osticket")
    assert f"ai-bridge req-{run.id} ticket 200" in log
    private = {"text": "a very special sentence", "address": run.email()}
    keys = {"reading key": bridge.keys.reading, "action key": bridge.keys.action}
    shown = [name for name, value in (private | keys).items() if value in log]
    assert shown == []  # names only: a failure must not print a key


def test_osticket_itself_removes_tags_from_a_subject(run: Run) -> None:
    ticket_id = run.ticket(subject='Cannot reach <your-host> & "db"')
    assert run.detail(ticket_id)["ticket"]["subject"].split() == ["Cannot", "reach", "&", '"db"']
