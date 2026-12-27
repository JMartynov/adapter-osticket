"""Finding and counting tickets on a real osTicket: POST /tickets/search and its numbers (OT-04)."""

# ruff: noqa: S608 - the statements hold only numbers and names made by these tests
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

import pytest
import yaml
from bridge_client import Bridge, Run, ago, edit_field

pytestmark = pytest.mark.osticket_docker

SEARCH, COUNTS = "/tickets/search", "/tickets/search/counts"


def find(bridge: Bridge, **filters: Any) -> list[int]:
    """Ids of all pages. The numbers per status must say the same."""
    found: list[int] = []
    body = {"limit": 50, **filters}
    while True:
        answer = bridge.post(SEARCH, body)
        assert answer.status == 200, answer.body
        found += [item["ticket_id"] for item in answer.body["items"]]
        if not answer.body["has_more"]:
            break
        body["cursor"] = answer.body["next_cursor"]
    left_out = ("sort", "limit", "cursor")
    counts = bridge.post(COUNTS, {k: v for k, v in filters.items() if k not in left_out})
    assert counts.status == 200, counts.body
    assert counts.body["total"] == sum(one["count"] for one in counts.body["counts"])
    assert counts.body["total"] == len(found)
    return found


def many(run: Run, amount: int, **changes: Any) -> list[int]:
    """Tickets of one customer, the first one with the oldest contact."""
    tickets = [
        {
            "key": f"n{i:02}",
            "subject": f"Number {i}",
            "customer": {"email": run.email(), "name": "Test Customer"},
            "created_at": ago(days=60 - i),
            "entries": [{"kind": "client", "body": f"text {i}", "created_at": ago(days=60 - i)}],
        }
        | changes
        for i in range(amount)
    ]
    ids = run.seed(tickets=tickets)
    return [ids[f"ticket:n{i:02}"] for i in range(amount)]


@pytest.fixture
def word(run: Run) -> str:
    """A word that only this test uses."""
    return f"w{run.id}"


@pytest.fixture
def limited(bridge: Bridge) -> Iterator[None]:
    """The bridge's account may see only tickets assigned to it."""
    bot = bridge.ids["bot"]
    bridge.stand.query(f"UPDATE ost_staff SET assigned_only=1 WHERE staff_id={bot}")
    yield
    bridge.stand.query(f"UPDATE ost_staff SET assigned_only=0 WHERE staff_id={bot}")


# ------------------------------------------------------------------------------------- items


def test_one_item(bridge: Bridge, run: Run, word: str) -> None:
    ticket_id = run.ticket(
        subject=f"Größe & ({word})",
        priority_id=3,
        due_at="2026-12-31T12:00:00Z",
        created_at=ago(days=9),
        entries=[
            {"kind": "client", "format": "html", "created_at": ago(days=9)}
            | {"body": f"<p>first\n&amp; line</p><p>{'x' * 2500}</p>"},
            {"kind": "staff", "body": "answer", "created_at": ago(days=8)},
            {"kind": "client", "body": "one", "created_at": "2026-12-20T10:00:00Z"},
            {"kind": "client", "body": "two", "created_at": "2026-12-21T10:00:00Z"},
            {"kind": "internal_note", "body": "note", "created_at": "2026-12-22T10:00:00Z"},
        ],
    )
    answer = bridge.post(SEARCH, {"text": word})
    assert answer.body["has_more"] is False
    assert answer.body["next_cursor"] is None
    (item,) = answer.body["items"]
    ticket = run.detail(ticket_id)["ticket"]
    extra = {"excerpt", "last_contact_at", "waiting_since"}
    assert {k: v for k, v in item.items() if k not in extra} == {
        k: ticket[k] for k in item if k not in extra
    }
    assert item["excerpt"].startswith("first & line xxx")
    assert len(item["excerpt"]) == 2000
    assert item["last_contact_at"] == "2026-12-21T10:00:00Z"
    assert item["waiting_since"] == "2026-12-20T10:00:00Z"
    run.act(ticket_id, "reply", text="solved")
    (item,) = bridge.post(SEARCH, {"text": word}).body["items"]
    assert item["waiting_since"] is None
    assert item["last_contact_at"] > "2026-12-22"


def test_health_names_the_new_function(bridge: Bridge) -> None:
    health = bridge.get("/health").body
    assert (health["contract"], health["capabilities"]["ticket_search"]) == ("1.2", True)


# ----------------------------------------------------------------------------------- filters


def test_every_filter(bridge: Bridge, run: Run) -> None:
    second, agent = bridge.ids["open_department"], bridge.ids["agent"]
    first, other, closed = many(run, 3)
    bridge.stand.query(
        f"UPDATE ost_ticket SET dept_id={second}, isoverdue=1 WHERE ticket_id={other}"
    )
    run.act(first, "assign")
    run.act(closed, "close")
    everything = {first, other, closed}

    def among(**filters: Any) -> set[int]:
        return set(find(bridge, **filters)) & everything

    status = {t: run.detail(t)["ticket"]["status_id"] for t in everything}
    assert among() == everything
    assert among(state="open") == {first, other}
    assert among(state="closed") == {closed}
    assert among(state="archived") == set()
    assert among(status_ids=[status[closed]]) == {closed}
    assert among(status_ids=[status[closed], status[first]]) == everything
    assert among(department_ids=[second]) == {other}
    assert among(department_ids=list(range(1, 201))) == everything
    assert among(staff_id=agent) >= {first}
    assert among(unassigned=True, state="open") == {other}
    assert among(overdue=True) == {other}
    assert among(created_from=ago(days=59.5)) == {other, closed}
    assert among(created_to=ago(days=59.5)) == {first}
    assert among(contact_from=ago(days=59.5), contact_to=ago(days=58.5)) == {other}
    assert among(state="open", overdue=True, department_ids=[second, 1]) == {other}
    number = run.detail(first)["ticket"]["number"]
    assert among(number=number) == {first}
    team = int(bridge.stand.query("SELECT MIN(team_id) FROM ost_team")[0][0])
    bridge.stand.query(f"UPDATE ost_ticket SET team_id={team} WHERE ticket_id={other}")
    assert among(unassigned=True, state="open") == set()


def test_the_start_of_a_range_belongs_to_it_and_the_end_does_not(bridge: Bridge, run: Run) -> None:
    ticket_id = run.ticket()
    (item,) = [i for i in _items(bridge, run) if i["ticket_id"] == ticket_id]
    for name, time_ in (("created", item["created_at"]), ("contact", item["last_contact_at"])):
        assert ticket_id in find(bridge, **{f"{name}_from": time_})
        assert ticket_id not in find(bridge, **{f"{name}_to": time_})


def _items(bridge: Bridge, run: Run) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = bridge.post(SEARCH, {"limit": 50}).body["items"]
    return items


@pytest.mark.parametrize(
    "wrong",
    [
        {"unknown": 1},
        {"_method": "DELETE"},
        {"text": ""},
        {"text": " "},
        {"text": "x" * 201},
        {"text": None},
        {"text": ["word"]},
        {"text": "a\u0000b"},
        {"text": "the ab +-*"},
        {"state": "deleted"},
        {"state": "OPEN"},
        {"state": None},
        {"status_ids": []},
        {"status_ids": 1},
        {"status_ids": ["1"]},
        {"status_ids": [0]},
        {"department_ids": list(range(1, 202))},
        {"department_ids": {"1": 1}},
        {"staff_id": 0},
        {"staff_id": "1 OR 1=1"},
        {"staff_id": 1, "unassigned": True},
        {"unassigned": False},
        {"overdue": 1},
        {"created_from": "2026-12-23"},
        {"contact_to": "yesterday"},
        {"created_from": "1900-01-01T00:00:00Z"},
        {"created_to": "2099-01-01T00:00:00Z"},
        {"contact_from": "1970-01-01T00:00:00Z"},
        {"contact_to": "2038-01-19T03:14:07Z"},
        {"number": ""},
        {"sort": "created_desc"},
        {"limit": 0},
        {"limit": 51},
        {"limit": "20"},
        {"cursor": ""},
        {"cursor": "abc"},
    ],
    ids=lambda wrong: json.dumps(wrong)[:40],
)
def test_wrong_requests_are_refused(bridge: Bridge, wrong: dict[str, Any]) -> None:
    answer = bridge.post(SEARCH, wrong)
    assert answer.error == (422, "VALIDATION_ERROR", [])
    assert answer.body["stored"] == "no"
    assert bridge.post(COUNTS, wrong).status == 422


def test_only_the_reading_key_and_only_post(bridge: Bridge) -> None:
    for path in (SEARCH, COUNTS):
        assert bridge.post(path, {}, bridge.keys.action).error[1] == "KEY_NOT_ALLOWED"
        assert bridge.post(path, {}, "x" * 43).error[1] == "UNAUTHORIZED"
        assert bridge.get(path).error[1] == "METHOD_NOT_ALLOWED"
        assert bridge.call("POST", path, query={"_method": "GET"}, body={}).status == 400
    for field in ("sort", "limit", "cursor"):
        assert bridge.post(COUNTS, {field: "contact_desc"}).status == 422


# ------------------------------------------------------------------------------------- pages


@pytest.mark.parametrize("sort", ["contact_desc", "contact_asc"])
def test_pages_keep_the_order_also_between_equal_times(bridge: Bridge, run: Run, sort: str) -> None:
    same = {"created_at": "2026-12-01T10:00:00Z"}
    entries = [{"kind": "client", "body": "x", **same}]
    ids = many(run, 7, **same, entries=entries)
    found = find(
        bridge,
        limit=2,
        sort=sort,
        contact_to="2026-12-01T10:00:01Z",
        contact_from="2026-12-01T10:00:00Z",
    )
    assert found == (ids if sort == "contact_asc" else ids[::-1])


def test_the_order_is_the_last_contact(bridge: Bridge, run: Run) -> None:
    ids = many(run, 3)

    def order() -> list[int]:
        return [t for t in find(bridge, limit=1) if t in ids]

    assert order() == ids[::-1]
    run.note(ids[1], "a note is no contact", "AIB1-order-note")
    run.act(ids[1], "assign")
    assert order() == ids[::-1]
    run.answer(ids[0], "still broken")
    assert order() == [ids[0], ids[2], ids[1]]


def test_a_cursor_belongs_to_its_filters(bridge: Bridge, run: Run) -> None:
    many(run, 3)
    body = {"limit": 1, "state": "open", "department_ids": [1, 2]}
    cursor = bridge.post(SEARCH, body).body["next_cursor"]
    assert bridge.post(SEARCH, body | {"cursor": cursor}).status == 200
    assert bridge.post(SEARCH, body | {"cursor": cursor, "limit": 5}).status == 200
    same = {"cursor": cursor, "department_ids": [2, 1, 1]}
    assert bridge.post(SEARCH, body | same).status == 200
    for change in ({"state": "closed"}, {"sort": "contact_asc"}, {"text": "word"}):
        assert bridge.post(SEARCH, body | {"cursor": cursor} | change).status == 422
    sweep = bridge.get("/changes").body["next_cursor"]
    assert bridge.post(SEARCH, body | {"cursor": sweep}).status == 422
    assert bridge.get("/changes", cursor=cursor).status == 422


def test_a_ticket_that_changes_between_two_pages(bridge: Bridge, run: Run) -> None:
    ids = many(run, 4)
    body = {"limit": 2, "contact_from": ago(days=70)}
    scope = {"created_to": ago(days=56.5), "created_from": ago(days=60.5)}
    first = bridge.post(SEARCH, body | scope).body
    run.answer(ids[1], "moved to the top")
    second = bridge.post(SEARCH, body | scope | {"cursor": first["next_cursor"]}).body
    listed = [i["ticket_id"] for i in first["items"] + second["items"] if i["ticket_id"] in ids]
    assert listed == [ids[3], ids[2], ids[0]]


# ------------------------------------------------------------------------------------ rights


def test_hidden_tickets_are_not_found_and_not_counted(bridge: Bridge, run: Run, word: str) -> None:
    hidden = bridge.ids["hidden_department"]
    seen, unseen = many(run, 2, subject=f"about {word}")
    number = run.detail(unseen)["ticket"]["number"]
    status = run.detail(unseen)["ticket"]["status_id"]
    bridge.stand.query(f"UPDATE ost_ticket SET dept_id={hidden} WHERE ticket_id={unseen}")
    assert find(bridge, text=word) == [seen]
    assert find(bridge, text=word, department_ids=[hidden]) == []
    assert find(bridge, department_ids=[hidden]) == []
    assert find(bridge, number=number) == []
    assert unseen not in find(bridge, status_ids=[status])
    unknown = bridge.post(SEARCH, {"department_ids": [4000000]}).body
    assert unknown == bridge.post(SEARCH, {"department_ids": [hidden]}).body


@pytest.mark.usefixtures("limited")
def test_an_account_limited_to_assigned_tickets(bridge: Bridge, run: Run, word: str) -> None:
    bot = bridge.ids["bot"]
    mine, team, referred, other, closed = many(run, 5, subject=f"about {word}")
    query = bridge.stand.query
    team_id = int(query("SELECT MIN(team_id) FROM ost_team")[0][0])
    query(f"INSERT INTO ost_team_member (team_id, staff_id, flags) VALUES ({team_id}, {bot}, 1)")
    try:
        query(f"UPDATE ost_ticket SET staff_id={bot} WHERE ticket_id IN ({mine}, {closed})")
        query(f"UPDATE ost_ticket SET team_id={team_id} WHERE ticket_id={team}")
        query(f"UPDATE ost_ticket SET status_id=3 WHERE ticket_id={closed}")
        query(
            "INSERT INTO ost_thread_referral (thread_id, object_id, object_type, created)"
            f" SELECT id, {bot}, 'S', NOW() FROM ost_thread"
            f" WHERE object_type='T' AND object_id={referred}"
        )
        assert sorted(find(bridge, text=word)) == sorted([mine, team, referred])
        assert set(find(bridge)) & {mine, team, referred, other, closed} == {mine, team, referred}
        assert find(bridge, state="closed", text=word) == []
    finally:
        query(f"DELETE FROM ost_team_member WHERE staff_id={bot}")
        query(f"DELETE FROM ost_thread_referral WHERE object_id={bot} AND object_type='S'")


@pytest.mark.usefixtures("limited")
@pytest.mark.parametrize("refers", [True, False])
def test_a_ticket_that_somebody_else_closed(
    bridge: Bridge, run: Run, word: str, refers: bool
) -> None:
    """osTicket's setting auto_refer_closed, on by default, refers it to the person who had it."""
    ticket_id = run.ticket(subject=word)
    query, bot = bridge.stand.query, bridge.ids["bot"]
    query(f"UPDATE ost_ticket SET staff_id={bot} WHERE ticket_id={ticket_id}")
    where = "WHERE namespace='core' AND `key`='auto_refer_closed'"
    assert query(f"SELECT value FROM ost_config {where}") in ([], [["1"]])
    query(f"DELETE FROM ost_config {where}")
    query(
        "INSERT INTO ost_config (namespace, `key`, value)"
        f" VALUES ('core', 'auto_refer_closed', '{refers:d}')"
    )
    try:
        assert find(bridge, text=word) == [ticket_id]
        run.act(ticket_id, "close")
        assert find(bridge, text=word) == ([ticket_id] if refers else [])
        assert bridge.get(f"/tickets/{ticket_id}").status == (200 if refers else 404)
    finally:
        query(f"UPDATE ost_config SET value='1' {where}")


@pytest.mark.usefixtures("limited")
def test_referrals_to_a_team_and_to_a_department(bridge: Bridge, run: Run, word: str) -> None:
    """Tickets of a hidden department, referred to groups with and without the bridge's account."""
    query, bot, hidden = bridge.stand.query, bridge.ids["bot"], bridge.ids["hidden_department"]
    team, foreign_team, dept, foreign_dept, nobody = many(run, 5, subject=f"about {word}")
    everything = f"{team}, {foreign_team}, {dept}, {foreign_dept}, {nobody}"
    query(f"UPDATE ost_ticket SET dept_id={hidden} WHERE ticket_id IN ({everything})")
    own_team = int(query("SELECT MIN(team_id) FROM ost_team")[0][0])
    query(f"INSERT INTO ost_team_member (team_id, staff_id, flags) VALUES ({own_team}, {bot}, 1)")
    referrals = {
        team: ("E", own_team),
        foreign_team: ("E", own_team + 1000),
        dept: ("D", bridge.ids["open_department"]),
        foreign_dept: ("D", hidden),
    }
    try:
        assert find(bridge, text=word) == []
        for ticket_id, (kind, target) in referrals.items():
            query(
                "INSERT INTO ost_thread_referral (thread_id, object_id, object_type, created)"
                f" SELECT id, {target}, '{kind}', NOW() FROM ost_thread"
                f" WHERE object_type='T' AND object_id={ticket_id}"
            )
        assert sorted(find(bridge, text=word)) == sorted([team, dept])
        for ticket_id in (team, foreign_team, dept, foreign_dept, nobody):
            seen = bridge.get(f"/tickets/{ticket_id}").status == 200
            assert seen is (ticket_id in (team, dept))
    finally:
        query(f"DELETE FROM ost_team_member WHERE staff_id={bot}")
        query(
            "DELETE r FROM ost_thread_referral r JOIN ost_thread h ON h.id=r.thread_id"
            f" WHERE h.object_type='T' AND h.object_id IN ({everything})"
        )


# -------------------------------------------------------------------- deleted and merged ones


def test_deleted_tickets_are_gone(bridge: Bridge, run: Run, word: str) -> None:
    marked, removed, kept = many(run, 3, subject=f"about {word}")
    number = run.detail(marked)["ticket"]["number"]
    status = int(
        bridge.stand.query("SELECT MIN(id) FROM ost_ticket_status WHERE state='deleted'")[0][0]
    )
    bridge.stand.query(f"UPDATE ost_ticket SET status_id={status} WHERE ticket_id={marked}")
    run.act(removed, "delete")
    assert bridge.get(f"/tickets/{removed}").error[1] == "NOT_FOUND"
    assert find(bridge, text=word) == [kept]
    assert find(bridge, number=number) == []
    assert find(bridge, status_ids=[status]) == []
    counts = bridge.post(COUNTS, {}).body["counts"]
    assert status not in [one["status_id"] for one in counts]


@pytest.mark.parametrize("merge_type", ["combine", "separate"])
def test_a_text_of_a_merged_ticket_finds_the_parent(
    bridge: Bridge, run: Run, word: str, merge_type: str
) -> None:
    parent, linked = many(run, 2, subject=f"about {word}")
    other = {"email": run.email("b"), "name": "B"}
    child = run.ticket(f"child {word} {word}x", customer=other)
    number = run.detail(child)["ticket"]["number"]
    run.act(linked, "link", other_ticket_id=parent)
    run.act(child, "merge_into", other_ticket_id=parent, merge_type=merge_type)
    assert find(bridge, text=f"{word}x") == [parent]
    assert sorted(find(bridge, text=word)) == sorted([parent, linked])
    assert child not in find(bridge)
    assert child not in find(bridge, state="closed")
    assert find(bridge, number=number) == [child]


# -------------------------------------------------------------------------------- text search


def test_what_a_text_is_compared_with(bridge: Bridge, run: Run, word: str) -> None:
    ticket_id = run.ticket(
        f"message {word}m",
        subject=f"subject {word}s",
        customer={"email": run.email(), "name": f"{word}c", "organization": f"{word}o"},
    )
    edit_field(bridge, ticket_id, "product_version", f"{word}f")
    run.act(ticket_id, "reply", text=f"reply {word}r")
    run.note(ticket_id, f"note {word}n", f"AIB1-{word}i")
    number = run.detail(ticket_id)["ticket"]["number"]
    index = str(bridge.stand.query("SELECT content FROM ost__search"))
    assert (f"{word}n" in index, f"{word}f" in index) == (True, True)
    for ending in "msr":
        assert find(bridge, text=f"{word}{ending}") == [ticket_id]
    for ending in "ncofi":
        assert find(bridge, text=f"{word}{ending}") == [], ending
    assert find(bridge, text=f"{number} {word}s") == [ticket_id]
    assert find(bridge, text=f"{word}s {word}f") == []
    assert find(bridge, text=f"{word}s {word}r") == []
    assert find(bridge, text=f"message {word}m") == [ticket_id]
    assert find(bridge, text=word) == [ticket_id]
    assert find(bridge, text=word.upper(), state="closed") == []


def test_words_and_signs(bridge: Bridge, run: Run, word: str) -> None:
    text = (
        f"{word} read-only read-the-docs tool-3x 2026.1.3 E11000 ERR_CONNECTION_RESET 27017"
        " someone@example.test Größe ошибка a<bit&byte connection"
    )
    ticket_id = run.ticket(text, subject="Q&A (tag) 1 < 2 100%_x\\y")
    more = ["ERR_CONN", "connect", "größe", "(connection)", "'2026.1.3'", "only-read", "docs/read"]
    for one in [*text.split(), *more]:
        assert find(bridge, text=f"{word} {one}") == [ticket_id], one
    for one in ("nnection", "missingword", "gadget-3x", "2027.1.3", "someone@example.org"):
        assert find(bridge, text=f"{word} {one}") == [], one
    number = run.detail(ticket_id)["ticket"]["number"]
    for one in ("tag", "100%_x\\y", "Q&A <tag>", "2 < 1 tag"):
        assert find(bridge, text=f"{number} {one}") == [ticket_id], one
    for one in ("100__x", "101%", "tag%100x"):
        assert find(bridge, text=f"{number} {one}") == [], one


def test_at_most_ten_words(bridge: Bridge, run: Run, word: str) -> None:
    more = [f"word{letter}" for letter in "abcdefghi"]
    ticket_id = run.ticket(" ".join([word, *more]))
    ten = " ".join([word, *more, word, "the", "x"])
    assert find(bridge, text=ten) == [ticket_id]
    for path in (SEARCH, COUNTS):
        assert bridge.post(path, {"text": f"{ten} wordj"}).error[:2] == (422, "VALIDATION_ERROR")


def test_characters_the_database_connection_cannot_carry(
    bridge: Bridge, run: Run, word: str
) -> None:
    ticket_id = run.ticket(f"{word} abc")
    rare = "\U00020000\U00020001\U00020002"
    answer = bridge.post(SEARCH, {"text": f"{word} abc{rare}-{rare} \U0001f600"})
    assert [item["ticket_id"] for item in answer.body["items"]] == [ticket_id]
    assert answer.body["search"]["ignored_words"] == [f"abc{rare}", rare]
    assert bridge.post(SEARCH, {"text": rare}).error[1] == "VALIDATION_ERROR"


def test_words_the_index_does_not_have(bridge: Bridge, run: Run, word: str) -> None:
    ticket_id = run.ticket(f"This is the {word} on db")
    answer = bridge.post(SEARCH, {"text": f"This, the {word} (on) db 1.3 +"})
    assert [item["ticket_id"] for item in answer.body["items"]] == [ticket_id]
    assert answer.body["search"]["ignored_words"] == ["This", "the", "on", "db", "1", "3"]
    assert answer.body["search"]["fields"] == ["number", "subject", "messages", "replies"]
    counts = bridge.post(COUNTS, {"text": word}).body
    assert (counts["search"]["ignored_words"], counts["total"]) == ([], 1)
    assert bridge.post(SEARCH, {}).body["search"] is None


def test_the_state_of_the_index_is_osticket_s_own(bridge: Bridge) -> None:
    where = "WHERE namespace='mysqlsearch' AND `key`='reindex'"
    before = bridge.stand.query(f"SELECT value FROM ost_config {where}")[0][0]
    try:
        for value, complete in (("1", False), ("0", True)):
            bridge.stand.query(f"UPDATE ost_config SET value='{value}' {where}")
            info = bridge.post(SEARCH, {"text": "word"}).body["search"]
            assert info["is_index_complete"] is complete
    finally:
        bridge.stand.query(f"UPDATE ost_config SET value='{before}' {where}")


@pytest.mark.parametrize(
    "attack",
    [
        "abc' OR '1'='1",
        "abc') IN BOOLEAN MODE) OR 1=1 -- ",
        'abc" @5 "def',
        "+abc -def ~ghi <jkl >mno (pqr) @2",
        "abc*** ***def",
        "abc\\' UNION SELECT passwd FROM ost_staff #",
        "abc?",
        "%",
        "abc%' -- ",
        "\U0001f600 abc",
        "x" * 200,
        "a.b.c.d.e.f " * 16,
        "\u202eabc\u200b",
    ],
)
def test_operators_and_attacks_are_only_words(bridge: Bridge, run: Run, attack: str) -> None:
    ticket_id = run.ticket("nothing special")
    answer = bridge.post(SEARCH, {"text": attack})
    assert answer.status in (200, 422), answer.body
    if answer.status == 200:
        assert ticket_id not in [item["ticket_id"] for item in answer.body["items"]]


def test_a_subject_that_changed_later(bridge: Bridge, run: Run, word: str) -> None:
    ticket_id = run.ticket(subject=f"{word}old")
    edit_field(bridge, ticket_id, "subject", f"{word}new")
    assert run.detail(ticket_id)["ticket"]["subject"] == f"{word}new"
    assert find(bridge, text=f"{word}new") == [ticket_id]
    # osTicket keeps the first subject with the first message.
    assert find(bridge, text=f"{word}old") == [ticket_id]


# ---------------------------------------------------------------------------------- operation


def test_the_number_of_queries_does_not_grow(bridge: Bridge, run: Run) -> None:
    many(run, 25)

    def queries(limit: int) -> int:
        def total() -> int:
            return int(bridge.stand.query("SHOW GLOBAL STATUS LIKE 'Com_select'")[0][1])

        before = total()
        assert len(bridge.post(SEARCH, {"limit": limit}).body["items"]) == limit
        return total() - before

    # The stand's own health check asks the database too, so only the smallest numbers count.
    one, page = queries(1), queries(25)
    for _ in range(20):
        if one == page:
            break
        one, page = min(one, queries(1)), min(page, queries(25))
    assert one == page


@contextmanager
def index_locked(bridge: Bridge, seconds: int) -> Iterator[None]:
    """Every search has to wait, as if it was very slow."""
    sql = f"LOCK TABLES ost__search WRITE; DO SLEEP({seconds})"
    lock = threading.Thread(target=bridge.as_root, args=(sql,))
    lock.start()
    try:
        for _ in range(100):
            if bridge.stand.query("SHOW OPEN TABLES WHERE `Table`='ost__search' AND In_use > 0"):
                break
            time.sleep(0.1)
        yield
    finally:
        lock.join()


def test_slow_searches_are_stopped_and_leave_no_trace(bridge: Bridge, word: str) -> None:
    text = {"text": f"{word} secretword"}
    with index_locked(bridge, 14), ThreadPoolExecutor(2) as pool:
        started = time.monotonic()
        slow = [pool.submit(bridge.post, path, text) for path in (SEARCH, COUNTS)]
        time.sleep(2.5)
        third = bridge.post(SEARCH, text)
        assert third.error == (503, "BUSY", [])
        assert third.headers["retry-after"]
        assert bridge.post(SEARCH, {}).status == 200
        answers = [one.result() for one in slow]
        took = time.monotonic() - started
    assert [one.error for one in answers] == [(504, "SEARCH_TIMEOUT", [])] * 2
    assert {one.body["stored"] for one in [*answers, third]} == {"no"}
    assert 4 < took < 12
    assert word not in json.dumps([one.body for one in [*answers, third]])
    assert word not in bridge.stand.logs("osticket")
    found = bridge.stand.query(f"SELECT COUNT(*) FROM ost_syslog WHERE log LIKE '%{word}%'")
    assert found == [["0"]]
    # Both places are free again.
    assert find(bridge, text=word) == []


#: Runs inside osTicket's container, because separate calls would be slower than the time limit.
#: Waits until both places are taken, kills Apache's children (each has one PHP request; Apache
#: starts new ones), and prints after how many seconds both places were free.
KILL_BOTH = r"""
foreach (array("DBHOST", "DBUSER", "DBPASS") as $name) {
    preg_match("/define\('$name',\s*'(.*?)'\)/", file_get_contents($argv[1]), $found);
    $login[] = $found[1];
}
$database = new mysqli(...$login);
$taken = fn () => (int) $database->query("SELECT (IS_USED_LOCK('{$argv[2]}1') IS NOT NULL)"
    . " + (IS_USED_LOCK('{$argv[2]}2') IS NOT NULL)")->fetch_row()[0];
$wait = function (int $places) use ($taken): float {
    for ($start = microtime(true); $taken() !== $places; usleep(50000)) {
        microtime(true) - $start < 12 || exit("still not $places");
    }
    return microtime(true) - $start;
};
$wait(2);
exec('kill -9 $(cat /proc/1/task/1/children)');
echo $wait(0);
"""


def test_a_killed_request_frees_its_place(bridge: Bridge, word: str) -> None:
    name = "aib-" + hashlib.sha256(b"osticket|ost_").hexdigest()[:12] + "-search-"
    config = "/var/www/html/include/ost-config.php"
    with index_locked(bridge, 14), ThreadPoolExecutor(3) as pool:
        killer = pool.submit(
            bridge.stand.exec, "osticket", "php", "-r", KILL_BOTH, "--", config, name
        )
        slow = [pool.submit(bridge.post, SEARCH, {"text": word}) for _ in range(2)]
        assert float(killer.result()) < 8
        for one in slow:
            # Killed, and not ended by the time limit: no answer of the bridge.
            assert one.exception() or "error_code" not in one.result().body
    assert find(bridge, text=word) == []


def test_searching_changes_nothing(bridge: Bridge, run: Run) -> None:
    run.ticket("word")

    def writes() -> list[str]:
        names = "'Com_insert','Com_update','Com_delete','Com_replace','Com_lock_tables'"
        rows = bridge.stand.query(f"SHOW GLOBAL STATUS WHERE Variable_name IN ({names})")
        return [value for _, value in rows]

    def cost(path: str) -> bool:
        before = writes()
        assert bridge.post(path, {"text": "word"}).status == 200
        return writes() == before

    for path in (SEARCH, COUNTS):
        assert any(cost(path) for _ in range(4))


def test_the_openapi_file_refuses_the_same_requests(bridge: Bridge) -> None:
    """Fields and limits of the request schema are those of the plugin."""
    schema = bridge._specs["product"]["components"]["schemas"]["TicketSearchRequest"]  # noqa: SLF001
    assert schema["additionalProperties"] is False
    for name in schema["properties"]:
        answer = bridge.post(SEARCH, {name: {}})
        assert re.match(rf"{name}\b", answer.body["message"]), yaml.safe_dump(answer.body)
