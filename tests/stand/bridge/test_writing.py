"""Internal notes and approved field changes on a real osTicket."""

from __future__ import annotations

import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

import pytest
from bridge_client import Answer, Bridge, Run, ago

pytestmark = pytest.mark.osticket_docker
REF = "AIB1-20261223-abc"
OFF = ["status_id", "priority_id", "department_id", "staff_id", "team_id"]


def change(
    run: Run, ticket_id: int, changes: dict[str, int], mode: str = "apply", **more: Any
) -> Answer:
    """An approved change: the old values are read first, as the approval screen does."""
    ticket = run.detail(ticket_id)["ticket"]
    body = {
        "mode": mode,
        "expected_version": ticket["version_token"],
        "correlation_id": REF,
        "set": changes,
        "expected_from": {name: ticket[name] for name in changes},
        "not_after": ago(minutes=-10),
    }
    key = run.bridge.keys.action
    return run.bridge.post(f"/tickets/{ticket_id}/metadata", body | more, key)


def values(run: Run, ticket_id: int) -> dict[str, int | None]:
    ticket = run.detail(ticket_id)["ticket"]
    return {name: ticket[name] for name in OFF}


# ---------------------------------------------------------------------------------- notes


def test_a_note_is_stored_exactly_and_staff_see_the_same(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket()
    text = 'Host <your-host> & "x"\n\n\t– „Größe“ … принтер → 1 &lt; 2 </div><script>'
    answer = run.note(ticket_id, text, REF, title="Finding")
    note = answer.body
    assert (answer.status, note["already_existed"], note["text_changed"]) == (201, False, False)
    entry = run.detail(ticket_id)["entries"][-1]
    assert (entry["entry_id"], entry["body"]) == (note["note_id"], text)
    assert (entry["kind"], entry["is_bot"]) == ("internal_note", True)
    assert (entry["correlation_id"], entry["channel"]) == (REF, "other")
    assert note["new_version"] == run.version(ticket_id)
    stored = bridge.test("GET", f"/entries/{note['note_id']}/stored")
    assert stored["shown_as"] == "html"
    assert "<script>" not in stored["shown_value"]
    assert f"[ref:{REF}]" in stored["shown_value"]


def test_lost_characters_get_a_readable_form(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket()
    answer = run.note(ticket_id, "20 °C «a» \U0001f6a8", REF).body
    keeps_degree = bridge.stand.version in ("1.18.1", "1.16.6")
    degrees = "20 °C" if keeps_degree else "20 degrees C"
    assert answer["text_changed"] is True
    assert run.detail(ticket_id)["entries"][-1]["body"] == f'{degrees} "a" (warning)'


def test_the_announced_characters_are_really_the_lost_ones(run: Run, bridge: Bridge) -> None:
    """The bridge's list and osTicket's own behaviour, character by character."""
    ticket_id = run.ticket()
    listed = bridge.get("/health").body["capabilities"]["unstorable_characters"]
    ranges = [(int(a[2:], 16), int(b[2:], 16)) for a, b in listed]
    codes = [c for c in range(0xA1, 0x3000) if c not in (0xAD,) and chr(c).isprintable()]
    codes += [0x3042, 0x4E2D, 0xAC00, 0x1D11E, 0x1F600, 0x1F995]
    lost = set()
    for start in range(0, len(codes), 400):
        part = codes[start : start + 400]
        entry = run.answer(ticket_id, "\n".join(f"{c:x}={chr(c)}=" for c in part))
        value = bridge.test("GET", f"/entries/{entry}/stored")["value"]
        kept = dict(line.split("=", 1) for line in value.splitlines() if "=" in line)
        lost |= {c for c in part if kept.get(f"{c:x}") != f"{chr(c)}="}
    announced = {c for c in codes if any(a <= c <= b for a, b in ranges)}
    assert {hex(c) for c in lost - announced} == set()


def test_the_same_id_writes_only_once(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket()
    before = run.version(ticket_id)
    first = run.note(ticket_id, "first", REF).body
    # A repeat after a lost answer still names the old version.
    again = run.note(ticket_id, "other text", REF, expected_version=before)
    assert (again.status, again.body["already_existed"]) == (200, True)
    assert again.body["note_id"] == first["note_id"]
    marks = bridge.get(f"/tickets/{ticket_id}/note-marks", correlation_id=REF).body["notes"]
    assert [m["note_id"] for m in marks] == [first["note_id"]]
    assert (
        bridge.get(f"/tickets/{ticket_id}/note-marks", correlation_id="AIB1-none").body["notes"]
        == []
    )


def test_parallel_requests_with_one_id_write_one_note(run: Run) -> None:
    ticket_id = run.ticket()
    version = run.version(ticket_id)
    with ThreadPoolExecutor(6) as pool:
        jobs = [
            pool.submit(run.note, ticket_id, "x", REF, expected_version=version) for _ in range(6)
        ]
        answers = [job.result() for job in jobs]
    assert sorted(a.status for a in answers) == [200] * 5 + [201]
    assert len(run.detail(ticket_id)["entries"]) == 2


def test_of_two_parallel_writers_only_the_first_has_the_current_version(run: Run) -> None:
    ticket_id = run.ticket()
    version = run.version(ticket_id)
    with ThreadPoolExecutor(4) as pool:
        jobs = [
            pool.submit(run.note, ticket_id, f"n{n}", f"AIB1-writer-{n}", expected_version=version)
            for n in range(4)
        ]
        answers = [job.result() for job in jobs]
    assert sorted(a.status for a in answers) == [201, 409, 409, 409]
    refused = [a for a in answers if a.status == 409]
    assert {(a.error[1], a.body["stored"]) for a in refused} == {("STALE_CONTEXT", "no")}
    assert len(run.detail(ticket_id)["entries"]) == 2


def test_a_note_for_an_old_version_is_refused(run: Run) -> None:
    ticket_id = run.ticket()
    version = run.version(ticket_id)
    run.answer(ticket_id, "wait, there is more")
    stale = run.note(ticket_id, "x", REF, expected_version=version)
    assert (stale.error, stale.body["stored"]) == ((409, "STALE_CONTEXT", []), "no")
    assert run.note(ticket_id, "hand-off card", REF, expected_version=None).status == 201
    missing = run.bridge.post(f"/tickets/{ticket_id}/notes", {"body": "x", "correlation_id": REF})
    assert missing.error[1] == "VALIDATION_ERROR"


def test_a_quoted_mark_is_only_text(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket(f"I found this:\n[ref:{REF}]")
    assert bridge.get(f"/tickets/{ticket_id}/note-marks").body["notes"] == []
    note = run.note(ticket_id, f"Quote:\n[ref:{REF}]", "AIB1-other-id").body
    assert (note["already_existed"], note["correlation_id"]) == (False, "AIB1-other-id")
    entries = run.detail(ticket_id)["entries"]
    assert [e["correlation_id"] for e in entries] == [None, "AIB1-other-id"]
    assert entries[1]["body"].endswith(f"[ref:{REF}]")


def test_long_notes_and_long_ids(run: Run) -> None:
    ticket_id = run.ticket()
    longest = "a_b.c:d-" * 16
    note = run.note(ticket_id, "&" * 12_000, longest)
    assert note.status == 201
    entry = run.detail(ticket_id)["entries"][-1]
    assert (entry["body"], entry["correlation_id"]) == ("&" * 12_000, longest)
    assert run.note(ticket_id, "&" * 12_001, REF).error[1] == "VALIDATION_ERROR"
    assert run.note(ticket_id, "x", longest + "x").error[1] == "VALIDATION_ERROR"
    for title in ("", "a<b", "two\nlines", "x" * 101):
        assert run.note(ticket_id, "x", REF, title=title).error[1] == "VALIDATION_ERROR"


def test_a_note_changes_nothing_else_and_sends_nothing(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket(status_id=3)
    row = f"SELECT * FROM ost_ticket WHERE ticket_id = {ticket_id:d}"  # noqa: S608
    before = bridge.stand.query(row)
    mails = bridge.mail_count()
    assert run.note(ticket_id, "closed tickets can have notes", REF).status == 201
    after = bridge.stand.query(row)
    # osTicket itself sets lastupdate and, in some versions, updated.
    assert len([1 for a, b in zip(before[0], after[0], strict=True) if a != b]) <= 2
    assert run.detail(ticket_id)["ticket"]["state"] == "closed"
    assert bridge.mail_count() == mails


def test_no_note_on_an_archived_ticket(run: Run) -> None:
    ticket_id = run.ticket(status_id=4)
    refused = run.note(ticket_id, "x", REF)
    assert refused.error == (409, "ACTION_NOT_POSSIBLE", ["ticket_archived"])


def test_a_ticket_in_use_by_another_call_is_busy(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket()
    version = run.version(ticket_id)
    name = f"aib-{hashlib.sha256(b'osticket|ost_').hexdigest()[:12]}-{ticket_id}"
    hold = f"SELECT GET_LOCK('{name}', 0), SLEEP(20)"
    other = threading.Thread(target=bridge.stand.query, args=(hold,))
    other.start()
    while bridge.stand.query(f"SELECT IS_USED_LOCK('{name}') IS NULL") != [["0"]]:
        assert other.is_alive(), "the lock was never taken"
    busy = run.note(ticket_id, "x", REF, expected_version=version)
    assert (busy.error, busy.body["stored"]) == ((503, "BUSY", []), "no")
    assert int(busy.headers["retry-after"]) > 0
    other.join()
    assert run.note(ticket_id, "x", REF, expected_version=version).status == 201


# -------------------------------------------------------------------------- field changes


def test_after_installation_only_a_dry_run_works(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket()
    assert change(run, ticket_id, {"status_id": 3}).error == (403, "FEATURE_DISABLED", [])
    for key in (bridge.keys.reading, bridge.keys.action):
        body = {"mode": "dry_run", "expected_version": run.version(ticket_id)}
        body |= {"correlation_id": REF, "set": {"status_id": 3}}  # type: ignore[dict-item]
        answer = bridge.post(f"/tickets/{ticket_id}/metadata", body, key).body
        assert answer["changes"] == [{"field": "status_id", "from": 1, "to": 3}]
        assert answer["refused"] == ["field_not_enabled:status_id"]
        assert answer["new_version"] == body["expected_version"]
    body["mode"] = "apply"
    refused = bridge.post(f"/tickets/{ticket_id}/metadata", body, bridge.keys.reading)
    assert refused.error[1] == "KEY_NOT_ALLOWED"


def test_each_field_can_be_changed(run: Run, switched_on: Bridge) -> None:
    ids = switched_on.ids
    ticket_id = run.ticket()
    for changes in (
        {"priority_id": 4},
        {"staff_id": ids["agent"]},
        {"department_id": ids["open_department"]},
        {"status_id": 3},
        {"status_id": 1},
    ):
        before = values(run, ticket_id)
        answer = change(run, ticket_id, changes)
        assert answer.status == 200, answer.body
        name, wanted = next(iter(changes.items()))
        assert answer.body["changes"] == [{"field": name, "from": before[name], "to": wanted}]
        after = values(run, ticket_id)
        assert after[name] == wanted
        assert answer.body["new_version"] == run.version(ticket_id)
        others = {n for n in OFF if n != name and after[n] != before[n]}
        # Side effects of osTicket: a transfer or reopening can change the assignment.
        assert others <= ({"staff_id"} if name in ("department_id", "status_id") else set())
        if changes == {"status_id": 3}:
            assert after["staff_id"] == before["staff_id"], "the bot must not become the agent"
        assert change(run, ticket_id, changes, "dry_run").body["changes"] == []


def test_a_team_and_an_event_for_every_change(run: Run, switched_on: Bridge) -> None:
    switched_on.stand.query(
        "INSERT IGNORE INTO ost_team_member (team_id, staff_id, flags) VALUES"  # noqa: S608
        f" (1, {switched_on.ids['agent']:d}, 1)"
    )
    ticket_id = run.ticket()
    assert change(run, ticket_id, {"team_id": 1, "priority_id": 3}).status == 200
    events = switched_on.get(f"/tickets/{ticket_id}/events").body["events"]
    mine = {(e["type"], e["field"], e["new_value"]) for e in events if e["is_bot"]}
    assert mine == {("assignment_change", "team", "1"), ("priority_change", "priority", "3")}


def test_all_fields_at_once(run: Run, switched_on: Bridge) -> None:
    ids = switched_on.ids
    ticket_id = run.ticket(status_id=3)
    changes = {"department_id": ids["open_department"], "priority_id": 1, "status_id": 2}
    answer = change(run, ticket_id, changes)
    assert answer.status == 200, answer.body
    assert {n: values(run, ticket_id)[n] for n in changes} == changes


def test_one_impossible_field_refuses_everything(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket()
    version = run.version(ticket_id)
    try:
        bridge.setup(apply_priority=True)
        assert bridge.get("/health").body["capabilities"]["apply_fields"] == ["priority"]
        answer = change(run, ticket_id, {"priority_id": 4, "status_id": 3})
        assert answer.error == (409, "ACTION_NOT_POSSIBLE", ["field_not_enabled:status_id"])
        assert answer.body["stored"] == "no"
    finally:
        bridge.setup()
    assert run.version(ticket_id) == version


def test_what_cannot_be_applied(run: Run, switched_on: Bridge) -> None:
    ids = switched_on.ids
    query = switched_on.stand.query
    closed, open_one = run.ticket(status_id=3), run.ticket()
    query(
        "INSERT INTO ost_task (object_id, object_type, dept_id, flags, created, updated)"  # noqa: S608
        f" VALUES ({open_one:d}, 'T', 1, 1, NOW(), NOW())"
    )
    archived = run.ticket(status_id=4)
    locked = run.ticket()
    run.act(locked, "lock")
    deleted = int(query("SELECT id FROM ost_ticket_status WHERE state = 'deleted' LIMIT 1")[0][0])
    for ticket_id, changes, reason in (
        (closed, {"staff_id": ids["agent"]}, "ticket_closed"),
        (open_one, {"status_id": 3}, "open_tasks"),
        (open_one, {"status_id": 4}, "status_not_allowed"),
        (open_one, {"staff_id": 999}, "target_not_available"),
        (open_one, {"department_id": 999}, "target_not_available"),
        (open_one, {"priority_id": 99}, "target_not_available"),
        (archived, {"priority_id": 4}, "ticket_archived"),
        (locked, {"priority_id": 4}, "locked"),
        (open_one, {"status_id": deleted}, "status_not_allowed"),
    ):
        before = values(run, ticket_id)
        answer = change(run, ticket_id, changes)
        reasons = answer.error[2]
        if changes == {"status_id": deleted} and reasons == ["target_not_available"]:
            reasons = ["status_not_allowed"]
        assert reasons == [reason], (changes, answer.body)
        assert change(run, ticket_id, changes, "dry_run").body["refused"] == answer.error[2]
        assert values(run, ticket_id) == before
    query(f"DELETE FROM ost_task WHERE object_id = {open_one:d}")  # noqa: S608
    run.act(locked, "unlock")


def test_an_empty_required_field_prevents_closing(run: Run, switched_on: Bridge) -> None:
    ticket_id = run.ticket()
    query = switched_on.stand.query
    flags = query("SELECT flags FROM ost_form_field WHERE name = 'product_version'")[0][0]
    close_required = 0x4  # DynamicFormField::FLAG_CLOSE_REQUIRED
    try:
        query(
            f"UPDATE ost_form_field SET flags = {int(flags) | close_required:d}"  # noqa: S608
            " WHERE name = 'product_version'"
        )
        answer = change(run, ticket_id, {"status_id": 3})
        assert answer.error[2] == ["required_field_missing"]
    finally:
        query(f"UPDATE ost_form_field SET flags = {int(flags):d} WHERE name = 'product_version'")  # noqa: S608


def test_an_approval_covers_only_what_was_seen(run: Run, switched_on: Bridge) -> None:
    ticket_id = run.ticket()
    late = change(run, ticket_id, {"priority_id": 4}, not_after=ago(seconds=5))
    assert late.error == (409, "ACTION_NOT_POSSIBLE", ["approval_expired"])
    wrong = change(run, ticket_id, {"priority_id": 4}, expected_from={"priority_id": 1})
    assert wrong.error[1] == "STALE_CONTEXT"
    old = change(run, ticket_id, {"priority_id": 4}, expected_version="v1-" + "0" * 32)
    assert old.error[1] == "STALE_CONTEXT"
    faults: list[dict[str, Any]] = [
        {"expected_from": {"status_id": 1}},
        {"set": {}},
        {"set": {"status_id": None}},
    ]
    for broken in faults:
        assert change(run, ticket_id, {"priority_id": 4}, **broken).error[1] == "VALIDATION_ERROR"


def test_without_the_right_nothing_is_changed(run: Run, switched_on: Bridge) -> None:
    ticket_id = run.ticket()
    query = switched_on.stand.query
    try:
        query("UPDATE ost_role SET permissions = '{\"ticket.reply\":1}' WHERE name = 'Stand bot'")
        for changes in (
            {"status_id": 3},
            {"priority_id": 4},
            {"staff_id": switched_on.ids["agent"]},
        ):
            assert change(run, ticket_id, changes).error[2] == ["no_permission"], changes
    finally:
        switched_on.setup()


def test_names_of_staff_only_for_the_approver(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket()
    agent = bridge.ids["agent"]
    answer = change(run, ticket_id, {"staff_id": agent}, "dry_run").body
    assert list(answer["staff_names"]) == [str(agent)]
    assert "Standagent" in answer["staff_names"][str(agent)]
    body = {"mode": "dry_run", "expected_version": run.version(ticket_id), "correlation_id": REF}
    seen = bridge.post(f"/tickets/{ticket_id}/metadata", body | {"set": {"staff_id": agent}})
    assert seen.body["staff_names"] == {}


def test_changes_on_a_hidden_ticket(run: Run, switched_on: Bridge) -> None:
    ticket_id = run.ticket()
    version = run.version(ticket_id)
    hidden = switched_on.ids["hidden_department"]
    switched_on.stand.query(
        f"UPDATE ost_ticket SET dept_id = {hidden:d} WHERE ticket_id = {ticket_id:d}"  # noqa: S608
    )
    for mode in ("dry_run", "apply"):
        body: dict[str, Any] = {"mode": mode, "expected_version": version, "correlation_id": REF}
        body |= {
            "set": {"status_id": 3},
            "expected_from": {"status_id": 1},
            "not_after": ago(minutes=-10),
        }
        path = f"/tickets/{ticket_id}/metadata"
        assert switched_on.post(path, body, switched_on.keys.action).error[1] == "NOT_FOUND"
    status = switched_on.stand.query(
        f"SELECT status_id FROM ost_ticket WHERE ticket_id = {ticket_id:d}"  # noqa: S608
    )
    assert status == [["1"]]


def test_a_database_with_another_time_zone(run: Run, switched_on: Bridge) -> None:
    """All times come from one clock, the database's, and leave the bridge in UTC."""
    ticket_id = run.ticket()
    try:
        switched_on.as_root("SET GLOBAL time_zone = '+05:30'")
        earlier = ago(minutes=1)
        assert abs_seconds(switched_on.get("/health").body["server_time"], ago()) < 5
        assert run.note(ticket_id, "x", REF).status == 201
        entry = run.detail(ticket_id)["entries"][-1]
        assert abs_seconds(entry["created_at"], ago()) < 10
        found = switched_on.get("/changes", since=earlier, limit=100).body["items"]
        assert ticket_id in [item["ticket_id"] for item in found]
        late = change(run, ticket_id, {"priority_id": 4}, not_after=ago(seconds=5))
        assert late.error[2] == ["approval_expired"]
        assert change(run, ticket_id, {"priority_id": 4}).status == 200
    finally:
        switched_on.as_root("SET GLOBAL time_zone = 'SYSTEM'")


def test_a_client_whose_clock_is_ahead_misses_nothing(run: Run, bridge: Bridge) -> None:
    ticket_id = run.ticket()
    ahead = bridge.get("/changes", since=ago(minutes=-3)).body
    assert ahead["has_more"] is False
    run.note(ticket_id, "written before the client's time", REF)
    again = bridge.get("/changes", cursor=ahead["next_cursor"]).body
    assert ticket_id in [item["ticket_id"] for item in again["items"]]


def abs_seconds(one: str, other: str) -> float:
    return abs((datetime.fromisoformat(one) - datetime.fromisoformat(other)).total_seconds())
