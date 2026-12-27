"""Finding and counting tickets: what osTicket and the emulator must answer alike (OT-05).

What only a real osTicket can show (rights of an account, time limit, places) is in
``tests/stand/bridge/test_search.py``."""

from __future__ import annotations

from typing import Any

from bridge_client import ago
from scenarios import NOBODY, Seen, scenario

SEARCH, COUNTS = "/tickets/search", "/tickets/search/counts"
Fields = dict[str, Any]
#: Every one of them is refused, by the list and by the counts.
WRONG_FILTERS: dict[str, Fields] = {
    "unknown field": {"typo": 1},
    "empty text": {"text": " "},
    "long text": {"text": "x" * 201},
    "no text": {"text": None},
    "control character": {"text": "a\u0000b"},
    "only common and short words": {"text": "the ab +-*"},
    "only rare characters": {"text": "\U00020000\U00020001\U00020002"},
    "eleven words": {"text": " ".join(f"word{letter}" for letter in "abcdefghijk")},
    "deleted": {"state": "deleted"},
    "no status": {"status_ids": []},
    "zero": {"status_ids": [0]},
    "large id": {"staff_id": 4_294_967_296},
    "too many ids": {"department_ids": list(range(1, 202))},
    "a number as text": {"staff_id": "1"},
    "somebody and nobody": {"staff_id": 1, "unassigned": True},
    "not unassigned": {"unassigned": False},
    "a number as mark": {"overdue": 1},
    "a day": {"created_from": "2026-12-23"},
    "too early": {"contact_from": "1970-01-01T23:59:59Z"},
    "too late": {"created_to": "2038-01-18T00:00:01Z"},
    "no number": {"number": ""},
}
WRONG_PAGES: dict[str, Fields] = {
    "order": {"sort": "created_desc"},
    "limit 0": {"limit": 0},
    "limit 51": {"limit": 51},
    "limit as text": {"limit": "20"},
    "cursor": {"cursor": "abc"},
}


class Finder:
    """Tickets that share one word of the run, so that nothing else on a stand is found."""

    def __init__(self, seen: Seen) -> None:
        self.seen, self.run = seen, seen.run
        self.word = f"w{seen.run.id}"

    def ticket(self, message: str = "", days: float = 2, **changes: Any) -> int:
        text, at = f"{self.word} {message}", ago(days=days)
        entries = [{"kind": "client", "body": text, "created_at": at}]
        changes = {"created_at": at, "entries": entries} | changes
        return self.run.ticket(text, **changes)

    def found(self, words: str = "", **filters: Any) -> list[int]:
        """All pages for the shared word and more words, or for the ``text`` given. The counts
        must say the same."""
        filters = {"text": f"{self.word} {words}".strip()} | filters
        body: Fields = {"limit": 50} | filters
        ids: list[int] = []
        while True:
            answer = self.seen.bridge.post(SEARCH, body).body
            ids += [item["ticket_id"] for item in answer["items"]]
            if not answer["has_more"]:
                break
            body["cursor"] = answer["next_cursor"]
        names = {n: v for n, v in filters.items() if n not in ("sort", "limit")}
        assert self.seen.bridge.post(COUNTS, names).body["total"] == len(ids), filters
        return ids

    def check(self, what: str, wanted: list[int], words: str = "", **filters: Any) -> None:
        found = self.found(words, **filters)
        self.seen.fact(what, {"ticket_ids": found})
        assert found == wanted, (what, found, wanted)

    def delete(self, *tickets: int) -> None:
        for ticket in tickets:
            self.run.act(ticket, "delete")


@scenario("searchTickets")
def _search(seen: Seen) -> None:
    one, post = Finder(seen), seen.bridge.post
    _one_item(seen, one)
    _filters(seen, one)
    _closed_by_another_person(seen, one)
    _team_and_archive(seen, one)
    _merged(seen, one)
    _pages(seen, one)
    for name, wrong in (WRONG_FILTERS | WRONG_PAGES).items():
        seen.refused(name, post(SEARCH, wrong), "VALIDATION_ERROR")
    # Not GET: osTicket 1.16.6 and 1.18.1 follow it first, and the refusal then has no "stored".
    other = seen.bridge.call("POST", SEARCH, query={"_method": "POST"}, body={})
    seen.refused("another method in the address", other, "INVALID_REQUEST")


def _one_item(seen: Seen, one: Finder) -> None:
    lines = [("client", 9, f"<p>first\n&amp; {one.word}</p><p>{'x' * 2500}</p>")]
    lines += [("staff", 8, "answer"), ("client", 7, "one"), ("client", 6, "two")]
    entries = [
        {"kind": kind, "body": body, "format": "html", "created_at": ago(days=days)}
        for kind, days, body in [*lines, ("internal_note", 5, "note")]
    ]
    more: Fields = {"priority_id": 3, "due_at": "2026-12-31T12:00:00Z", "entries": entries}
    ticket = one.ticket(days=9, subject="Gr\u00f6\u00dfe & Farbe", **more)
    asked = {"text": f"The {one.word}, on (first)"}
    item = seen.see("one item", seen.bridge.post(SEARCH, asked))["items"][0]
    detail = one.run.detail(ticket)["ticket"]
    shared = set(item) & set(detail)
    assert {n: item[n] for n in shared} == {n: detail[n] for n in shared}
    assert item["last_contact_at"] == entries[3]["created_at"]
    assert item["waiting_since"] == entries[2]["created_at"]
    one.run.act(ticket, "reply", text="solved")
    item = seen.see("answered", seen.bridge.post(SEARCH, asked))["items"][0]
    assert item["waiting_since"] is None
    one.delete(ticket)
    seen.see("nothing found", seen.bridge.post(SEARCH, asked))


def _filters(seen: Seen, one: Finder) -> None:
    ids = seen.bridge.ids
    first = one.ticket("alpha", 30, department_id=ids["open_department"])
    second, third = one.ticket("beta", 20), one.ticket("gamma", 10)
    unseen = one.ticket("delta", 5, department_id=ids["hidden_department"])
    one.run.act(second, "assign")
    one.run.act(third, "close")
    everything = [third, second, first]
    number = one.run.detail(second)["ticket"]["number"]
    one.check("all", everything)
    one.check("oldest first", everything[::-1], sort="contact_asc")
    one.check("open", [second, first], state="open")
    one.check("status", [third], status_ids=[3])
    one.check("department", [first], department_ids=[ids["open_department"]])
    one.check("many departments", everything, department_ids=list(range(1, 201)))
    one.check("hidden department", [], department_ids=[ids["hidden_department"]])
    one.check("unknown department", [], department_ids=[NOBODY])
    one.check("a person", [second], staff_id=ids["agent"], state="open")
    one.check("the person who closed it", [third, second], staff_id=ids["agent"])
    one.check("nobody", [first], unassigned=True, state="open")
    one.check("nothing is overdue", [], overdue=True)
    one.check("number", [second], number=number)
    one.check("created", [second], created_from=ago(days=25), created_to=ago(days=15))
    one.check("contact", [third, second], contact_from=ago(days=25), contact_to=ago(days=1))
    one.check("the hidden one", [], "delta")
    created = one.run.detail(second)["ticket"]["created_at"]
    one.check("the start belongs to it", [third, second], created_from=created)
    one.check("the end does not", [first], created_to=created)
    one.run.note(first, "no contact", "saf-shared-0002")
    one.check("a note does not change the order", everything)
    one.run.answer(first, "still broken")
    one.check("a message does", [first, third, second])
    seen.bridge.hide(first)
    one.check("hidden now", [third, second])
    one.delete(first, unseen, second, third)
    one.check("deleted", [])


def _closed_by_another_person(seen: Seen, one: Finder) -> None:
    """The ticket belongs to the person who closed it, and is not overdue any more."""
    bot, agent = seen.bridge.ids["bot"], seen.bridge.ids["agent"]
    late, soon = ago(days=1), ago(days=-30)
    closed = one.ticket("closed", 9, staff_id=bot, due_at=late)
    planned = one.ticket("planned", 8, staff_id=bot, due_at=soon)
    merged = one.ticket("merged", 7, staff_id=bot, due_at=late)
    done = one.ticket("done", 6, staff_id=bot, status_id=3)
    parent = one.ticket("parent", 5)
    for ticket in (closed, planned, merged):
        seen.bridge.mark_overdue(ticket)
    one.check("overdue", [merged, planned, closed], overdue=True)
    one.check("before", [done, merged, planned, closed], staff_id=bot)
    for ticket in (closed, planned):
        one.run.act(ticket, "close", staff_id=agent)
    for ticket in (merged, done):
        one.run.act(ticket, "merge_into", other_ticket_id=parent, staff_id=agent)
    one.check("not overdue any more", [], overdue=True)
    one.check("of the first person", [], staff_id=bot)
    one.check("of the person who closed them", [planned, closed], staff_id=agent)
    names = {"closed": closed, "planned": planned, "merged": merged, "closed before": done}
    after = {name: one.run.detail(ticket)["ticket"] for name, ticket in names.items()}
    seen.fact("after", after)
    assert [t["staff_id"] for t in after.values()] == [agent, agent, agent, bot]
    assert [t["due_at"] for t in after.values()] == [None, soon, None, None]
    one.delete(merged, done, parent, planned, closed)


def _team_and_archive(seen: Seen, one: Finder) -> None:
    team = seen.bridge.get("/directory").body["teams"][0]["id"]
    of_a_team, archived = one.ticket("team", 3, team_id=team), one.ticket("old", 2, status_id=4)
    one.check("a team is somebody", [archived], unassigned=True)
    one.check("archived", [archived], state="archived")
    one.check("all but the archive", [of_a_team], state="open")
    one.delete(of_a_team, archived)


def _merged(seen: Seen, one: Finder) -> None:
    """The messages of a merged ticket are in its parent."""
    parent, linked = one.ticket("parent", 9), one.ticket("linked", 8)
    customer = {"email": one.run.email("b"), "name": "B"}
    child = one.ticket("child", 7, customer=customer, subject=f"{one.word} lonely")
    number = one.run.detail(child)["ticket"]["number"]
    asked = {"text": f"{one.word} parent"}
    before = seen.bridge.post(SEARCH, asked).body["items"][0]
    one.run.act(linked, "link", other_ticket_id=parent)
    one.run.act(child, "merge_into", other_ticket_id=parent)
    one.check("text of the child", [parent], "child")
    one.check("subject of the child", [parent], "lonely")
    one.check("parent and linked", [linked, parent])
    after = seen.bridge.post(SEARCH, asked).body["items"][0]
    assert after["last_contact_at"] == before["last_contact_at"]
    seen.see("the child by number", seen.bridge.post(SEARCH, {"number": number}))
    one.delete(linked, child, parent)


def _pages(seen: Seen, one: Finder) -> None:
    same = ago(days=3)
    lines = [{"kind": "client", "body": one.word, "created_at": same}]
    ids = [one.run.ticket(created_at=same, entries=lines) for _ in range(5)]
    one.check("newest first, two at a time", ids[::-1], limit=2)
    one.check("oldest first, two at a time", ids, limit=2, sort="contact_asc")
    get, post = seen.bridge.get, seen.bridge.post
    body: Fields = {"text": one.word, "limit": 2, "department_ids": [1, 2]}
    first = seen.see("first page", post(SEARCH, body))
    cursor = first["next_cursor"]
    body["cursor"] = cursor
    seen.see("second page", post(SEARCH, body | {"department_ids": [2, 1, 1], "limit": 1}))
    changes: list[Fields] = [{"state": "open"}, {"sort": "contact_asc"}, {"text": "other"}]
    for change in changes:
        seen.refused(f"a cursor and {change}", post(SEARCH, body | change), "VALIDATION_ERROR")
    sweep = get("/changes").body["next_cursor"]
    seen.refused("a cursor of changes", post(SEARCH, {"cursor": sweep}), "VALIDATION_ERROR")
    seen.refused("the other way", get("/changes", cursor=cursor), "VALIDATION_ERROR")


@scenario("countTickets")
def _counts(seen: Seen) -> None:
    one, post = Finder(seen), seen.bridge.post
    _words(one)
    closed, unseen, _ = (one.ticket("same word") for _ in range(3))
    one.run.act(closed, "close")
    seen.bridge.hide(unseen)
    asked: Fields = {"text": f"the {one.word} same"}
    body = seen.see("per status", post(COUNTS, asked))
    assert body["total"] == 2
    assert [c["count"] for c in body["counts"] if c["count"]] == [1, 1]
    seen.see("open", post(COUNTS, asked | {"state": "open"}))
    seen.see("one status", post(COUNTS, asked | {"status_ids": [3]}))
    seen.see("unknown status", post(COUNTS, asked | {"status_ids": [NOBODY]}))
    seen.see("no such state", post(COUNTS, asked | {"status_ids": [3], "state": "open"}))
    everything = post(COUNTS, {}).body
    assert everything["search"] is None
    seen.fact("listed", [{n: c[n] for n in ("status_id", "state")} for c in everything["counts"]])
    paging: dict[str, Fields] = {"order": {"sort": "contact_desc"}, "limit": {"limit": 5}}
    for name, wrong in (WRONG_FILTERS | paging | {"cursor": {"cursor": "abc"}}).items():
        seen.refused(name, post(COUNTS, wrong), "VALIDATION_ERROR")


MESSAGE = (
    "read-only read-the-docs tool-3x 2026.1.3 E11000 ERR_CONNECTION_RESET 27017 connection"
    " someone@example.test Gr\u00f6\u00dfe \u043e\u0448\u0438\u0431\u043a\u0430"
    " \u0441\u0432\u043e\u0439 caf\u00e9 \u0141\u00d3D\u0179 th\u00e9"
)
#: Words that find a ticket with this message, and words that do not. The database takes some
#: letters as equal (``o`` and an o with dots) and others not (``l`` and an l with a stroke).
FOUND = (
    "read-only only-read READ docs/read the*read tool-3x 2026.1.3 E11000 27017 connect"
    " ERR_CONNECTION_RESET ERR_CONN someone@example.test (connection) Cannot"
    " gr\u00f6\u00dfe GROSE CAFE \u0142\u00f3d\u017a"
    " \u0441\u0432\u043e\u0439 \u041e\u0428\u0418\u0411\u041a\u0410 replyword anothermessage"
)
NOT_FOUND = (
    "nnection missingword gadget-3x 2027.1.3 someone@example.org GR\u00d6SSE lodz"
    " \u0441\u0432\u043e\u0438 th\u00e9 noteword"
)


def _words(one: Finder) -> None:
    """What a text finds is the same on osTicket and on the emulator."""
    ticket = one.ticket(MESSAGE, subject="Cannot Q&A (tag) 100%_x\\y Gr\u00f6\u00dfe")
    one.run.act(ticket, "reply", text=f"replyword {one.word}r")
    one.run.answer(ticket, f"anothermessage {one.word}m")
    one.run.note(ticket, f"noteword {one.word}n", "saf-shared-0003")
    for words, wanted in ((FOUND, [ticket]), (NOT_FOUND, [])):
        for word in words.split():
            one.check(word, wanted, word)
    composed = [ticket] if one.seen.can_compose() else []
    one.check("a separate accent", composed, "cafe\u0301")
    one.check("words of two messages", [], "connection anothermessage")
    one.check("words of subject and reply", [], "Cannot replyword")
    for ending, wanted in {"r": [ticket], "m": [ticket], "n": []}.items():
        one.check(f"word with {ending}", wanted, text=f"{one.word}{ending}")
    many = "read only docs tool 2026 E11000 27017 caf\u00e9 Cannot"
    one.check("ten words, common and repeated ones too", [ticket], f"{many} the read")
    _title(one, ticket)
    entry = one.run.detail(ticket)["entries"][0]["entry_id"]
    one.run.act(ticket, "edit_entry", entry_id=entry, text=f"{one.word} corrected")
    one.check("the old text", [], "connection")
    one.check("the new text, with the first subject", [ticket], "corrected Cannot")
    one.delete(ticket)


def _title(one: Finder, ticket: int) -> None:
    """In number and subject a part of a word is enough."""
    number = one.run.detail(ticket)["ticket"]["number"]
    for part in ("tag", "annot", "100%_x\\y", "GROSE"):
        one.check(f"number and {part}", [ticket], text=f"{number} {part}")
    for part in ("100__x", "101%", "connection"):
        one.check(f"number and {part}", [], text=f"{number} {part}")
