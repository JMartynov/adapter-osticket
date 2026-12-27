"""OT-05: the connector's ticket search, list and count, against the emulator. That a filter is
applied at all is CONF-26; here is what osTicket and the contract add."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Coroutine
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, TypeVar

import httpx
import pytest
from emulated import Wired, wire
from saf_adapter_sdk import (
    CapabilityNotSupportedError,
    RateLimitError,
    TicketPage,
    TicketQuery,
    ValidationAdapterError,
)

from saf_adapter_osticket.config import parse_settings
from saf_adapter_osticket.emulator.model import now, stamp

T = TypeVar("T")
SCOPES = {"1": "support", "2": "sales"}


def go(call: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(call)


def ask(**filters: Any) -> TicketQuery:
    return TicketQuery(**{"acl_scopes": ("support",), **filters})


def found(wired: Wired, **filters: Any) -> list[str]:
    return [t.ticket_id for t in go(wired.adapter.search_tickets(ask(**filters))).items]


def bodies(wired: Wired) -> list[dict[str, Any]]:
    """What the connector asked the bridge for from now on."""
    seen: list[dict[str, Any]] = []
    http = wired.adapter.bridge.reading._http
    send = http.send

    async def noted(request: httpx.Request, **options: Any) -> httpx.Response:
        if "/search" in request.url.path:
            seen.append(json.loads(request.content))
        return await send(request, **options)

    http.send = noted  # type: ignore[method-assign]
    return seen


def old(days: int) -> dict[str, Any]:
    at = stamp(now() - timedelta(days=days))
    entries = [{"kind": "client", "body": f"Asked {days} days ago.", "created_at": at}]
    return {"created_at": at, "entries": entries}


# ------------------------------------------------------------------ access


def test_only_the_departments_of_the_caller_are_asked_for() -> None:
    wired = wire(department_scopes=SCOPES)
    sales = wired.add("sales")
    wired.emulator.desk.store.rows["ticket"][int(sales)]["department_id"] = 2
    asked = bodies(wired)
    assert found(wired) == [wired.ticket]
    assert found(wired, acl_scopes=("sales",)) == [sales]
    assert found(wired, acl_scopes=("support", "sales")) == [sales, wired.ticket]
    assert [a["department_ids"] for a in asked] == [[1], [2], [1, 2]]


def test_without_a_department_nothing_is_asked_and_every_number_is_zero() -> None:
    wired = wire(department_scopes=SCOPES)
    asked = bodies(wired)
    for scopes in ((), ("other",)):
        page = go(wired.adapter.search_tickets(ask(acl_scopes=scopes, text="start")))
        assert (page.items, page.total, page.next_cursor) == ([], 0, None)
        counts = go(wired.adapter.count_tickets_by_status(ask(acl_scopes=scopes)))
        assert counts and all(c.count == 0 for c in counts)
        [one] = go(
            wired.adapter.count_tickets_by_status(ask(acl_scopes=scopes, status_refs=("1",)))
        )
        assert (one.status_ref, one.count) == ("1", 0)
    assert asked == []


def test_without_a_department_the_other_filters_still_count() -> None:
    adapter = wire(department_scopes=SCOPES).adapter
    for scopes in (("support",), ()):
        counts = go(adapter.count_tickets_by_status(ask(acl_scopes=scopes, state="closed")))
        assert counts and {(c.state, c.count) for c in counts} == {("closed", 0)}
        with pytest.raises(ValidationAdapterError):
            go(adapter.search_tickets(ask(acl_scopes=scopes, status_refs=("open",))))


def test_a_wrong_department_is_refused_with_the_settings() -> None:
    with pytest.raises(ValidationAdapterError, match="department_scopes"):
        parse_settings({"department_scopes": {"abc": "support"}})


def test_a_department_missing_in_the_table_is_never_listed() -> None:
    wired = wire(department_scopes={"2": "sales"})
    scope = go(wired.adapter.get_ticket_bundle(wired.ticket)).acl_scope
    assert scope is not None
    assert found(wired, acl_scopes=("sales", scope)) == []


def test_without_a_table_the_rights_of_the_account_decide() -> None:
    wired = wire()
    asked = bodies(wired)
    page = go(wired.adapter.search_tickets(ask(acl_scopes=())))
    assert [t.acl_scope for t in page.items] == [None]
    assert "department_ids" not in asked[0]


# ------------------------------------------------------------------ finding


def test_a_ticket_is_found_by_its_number_and_shows_both() -> None:
    wired = wire()
    wired.add("second")
    number = wired.row["number"]
    [item] = go(wired.adapter.search_tickets(ask(text=number))).items
    assert (item.ticket_id, item.number) == (wired.ticket, number)
    assert go(wired.adapter.find_ticket_id(number)) == wired.ticket


def test_the_item_and_what_was_compared() -> None:
    wired = wire(department_scopes=SCOPES)
    page = go(wired.adapter.search_tickets(ask(text="does not start")))
    bundle = go(wired.adapter.get_ticket_bundle(wired.ticket))
    [item] = page.items
    same = ("number", "subject", "status_ref", "state", "priority_ref", "acl_scope", "created_at")
    assert all(getattr(item, name) == getattr(bundle, name) for name in same)
    assert item.excerpt == "It does not start."
    assert "customer messages" in page.searched_fields and page.total == 1 and not page.may_lag
    assert go(wired.adapter.search_tickets(ask())).searched_fields == ()


def test_an_incomplete_index_is_said() -> None:
    wired = wire(faults=["index_incomplete"])
    assert go(wired.adapter.search_tickets(ask(text="start"))).may_lag is True


def test_updated_is_the_last_contact() -> None:
    """A note or an opened ticket is no news from the customer."""
    wired = wire()
    older = wired.add("older", **old(3))
    before = go(wired.adapter.search_tickets(ask())).items
    note = wired.adapter.add_internal_note(older, "Looked at it.", "saf-search-0001")
    assert go(note).ok
    after = go(wired.adapter.search_tickets(ask())).items
    assert [t.ticket_id for t in after] == [wired.ticket, older]
    assert after == before
    assert found(wired, sort="updated_asc") == [older, wired.ticket]


def test_unassigned_means_neither_a_person_nor_a_team() -> None:
    wired = wire()
    of_team, of_person = wired.add("team"), wired.add("person")
    rows = wired.emulator.desk.store.rows["ticket"]
    rows[int(of_team)]["team_id"] = 1
    rows[int(of_person)]["staff_id"] = 5
    assert found(wired, unassigned=True) == [wired.ticket]
    assert found(wired, assigned_staff_ref="5") == [of_person]


@pytest.mark.parametrize("filters", [{"status_refs": ("open",)}, {"assigned_staff_ref": "0"}])
def test_an_impossible_id_is_refused_here(filters: dict[str, Any]) -> None:
    wired = wire()
    asked = bodies(wired)
    for call in (wired.adapter.search_tickets, wired.adapter.count_tickets_by_status):
        with pytest.raises(ValidationAdapterError):
            go(call(ask(**filters)))
    assert asked == []


def test_too_many_values_are_refused_and_not_cut() -> None:
    wired = wire()
    refs = tuple(str(n) for n in range(1, 202))
    with pytest.raises(ValidationAdapterError, match="more than 200"):
        go(wired.adapter.search_tickets(ask(status_refs=refs)))


def test_times_are_rounded_up_and_kept_in_the_range_of_the_database() -> None:
    wired = wire()
    asked = bodies(wired)
    part = datetime(2026, 12, 1, 9, 0, 0, 1, tzinfo=UTC)
    last = datetime.max.replace(tzinfo=timezone(-timedelta(hours=5)))
    first = datetime.min.replace(tzinfo=timezone(timedelta(hours=5)))
    go(wired.adapter.search_tickets(ask(created_after=first, created_before=last)))
    go(wired.adapter.search_tickets(ask(updated_after=part, updated_before=last)))
    assert asked[0]["created_from"] == "1970-01-02T00:00:00Z"
    assert asked[0]["created_to"] == asked[1]["contact_to"] == "2038-01-18T00:00:00Z"
    assert asked[1]["contact_from"] == "2026-12-01T09:00:01Z"


def test_line_breaks_in_a_text_are_spaces() -> None:
    assert len(found(wire(), text="does\x00not\r\nstart")) == 1


@pytest.mark.parametrize("text", ["the", " ".join(f"word{n}" for n in range(11))])
def test_a_text_that_cannot_be_searched_is_refused(text: str) -> None:
    with pytest.raises(ValidationAdapterError):
        go(wire().adapter.search_tickets(ask(text=text)))


def test_a_short_number_that_cannot_be_searched_is_compared_exactly() -> None:
    wired = wire(department_scopes=SCOPES)
    hidden = wired.add("hidden")
    rows = wired.emulator.desk.store.rows["ticket"]
    wired.row["number"], rows[int(hidden)]["number"] = "12", "13"
    rows[int(hidden)]["department_id"] = 2
    for text in ("12", "#12"):
        page = go(wired.adapter.search_tickets(ask(text=text)))
        assert [t.ticket_id for t in page.items] == [wired.ticket]
        assert page.searched_fields == ("ticket number",)
    of_hidden, of_missing = (go(wired.adapter.search_tickets(ask(text=t))) for t in ("13", "99"))
    assert of_hidden == of_missing and of_hidden.items == []


def test_a_number_that_can_be_searched_needs_one_request() -> None:
    wired = wire()
    assert found(wired, text=wired.row["number"]) == [wired.ticket]
    assert wired.posts("/tickets/search") == 1


# ------------------------------------------------------------------ pages and numbers


def pages(wired: Wired, query: TicketQuery) -> list[TicketPage]:
    async def all_pages() -> list[TicketPage]:
        read = [await wired.adapter.search_tickets(query)]
        while (cursor := read[-1].next_cursor) is not None:
            following = query.model_copy(update={"cursor": cursor})
            read.append(await wired.adapter.search_tickets(following))
        return read

    return go(all_pages())


def test_several_pages_and_their_total() -> None:
    wired = wire()
    for n in range(1, 5):
        wired.add(f"t{n}", **old(n))
    read = pages(wired, ask(limit=2))
    assert [len(p.items) for p in read] == [2, 2, 1]
    assert len({t.ticket_id for p in read for t in p.items}) == 5
    assert [p.total for p in read] == [None, None, None], "not known without counting"
    assert [p.total for p in pages(wired, ask(limit=5))] == [5]


def test_a_ticket_that_changes_between_two_pages_hides_no_other() -> None:
    """Contract, "Pages while tickets change": only the changed one can be missing."""
    wired = wire()
    others = [wired.add(f"t{n}", **old(n)) for n in range(1, 4)]
    first = go(wired.adapter.search_tickets(ask(limit=2)))
    desk = wired.emulator.desk
    desk.customer_message(desk.store.rows["ticket"][int(others[1])], "Any news?", 1)
    rest = go(wired.adapter.search_tickets(ask(limit=2, cursor=first.next_cursor)))
    assert [t.ticket_id for t in (*first.items, *rest.items)] == [
        wired.ticket,
        others[0],
        others[2],
    ]


@pytest.mark.parametrize("change", [{"state": "open"}, {"cursor": "no-cursor"}, {"cursor": "?"}])
def test_a_cursor_belongs_to_its_search(change: dict[str, Any]) -> None:
    wired = wire()
    wired.add("second")
    first = go(wired.adapter.search_tickets(ask(limit=1)))
    with pytest.raises(ValidationAdapterError):
        go(wired.adapter.search_tickets(ask(**{"cursor": first.next_cursor, **change})))


def test_numbers_per_status_with_filters() -> None:
    wired = wire()
    wired.add("second")
    counts = go(wired.adapter.count_tickets_by_status(ask(limit=1, cursor="ignored")))
    directory = go(wired.adapter.list_directory_and_acl())
    assert {c.status_ref for c in counts} == {s.ref for s in directory.statuses}
    assert sum(c.count or 0 for c in counts) == 2
    one = go(wired.adapter.count_tickets_by_status(ask(state="closed")))
    assert one and all((c.state, c.count) == ("closed", 0) for c in one)


# ------------------------------------------------------------------ faults


@pytest.mark.parametrize("text", ["start", "2024"])
def test_a_search_that_took_too_long_is_not_repeated(text: str) -> None:
    wired = wire(faults=["search_timeout"])
    with pytest.raises(ValidationAdapterError, match="took too long"):
        go(wired.adapter.search_tickets(ask(text=text)))
    assert wired.posts("/tickets/search") == 1 and wired.sleeps == []


def test_a_busy_search_is_repeated_and_then_said(monkeypatch: pytest.MonkeyPatch) -> None:
    wired = wire(faults=["search_busy"])
    assert found(wired, text="start") == [wired.ticket]
    assert wired.posts("/tickets/search") == 2 and len(wired.sleeps) == 1
    monkeypatch.setattr(wired.emulator, "_fault", lambda name, *_: name == "search_busy")
    with pytest.raises(RateLimitError):
        go(wired.adapter.count_tickets_by_status(ask(text="start")))


def test_an_older_plugin_offers_no_search() -> None:
    wired = wire(faults=["contract_1_0"])
    assert go(wired.adapter.get_capabilities()).supports_ticket_search is False
    for call in (wired.adapter.search_tickets, wired.adapter.count_tickets_by_status):
        with pytest.raises(CapabilityNotSupportedError, match="too old"):
            go(call(ask()))
    assert wired.posts("/search") == wired.posts("/counts") == 0


def test_the_text_is_in_no_log_and_no_error(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    address = "jane.doe@example.test"
    wired = wire(faults=["search_timeout"])
    with pytest.raises(ValidationAdapterError) as caught:
        go(wired.adapter.search_tickets(ask(text=address)))
    assert found(wired, text=address) == []
    assert "jane" not in caplog.text + repr(caught.value)
    assert "/tickets/search" in caplog.text
