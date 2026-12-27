"""Core issue #159: merged tickets with their numbers, and how many people get a public reply."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from emulated import Wired, wire
from saf_adapter_sdk import CanonicalTicketBundle

from saf_adapter_osticket import mapper
from saf_adapter_osticket.emulator.server import BridgeEmulator
from saf_adapter_osticket.wire import Ticket


def read(w: Wired, ticket: str) -> CanonicalTicketBundle:
    return asyncio.run(w.adapter.get_ticket_bundle(ticket))


def test_a_ticket_alone() -> None:
    w = wire()
    seen = read(w, w.add("alone"))
    assert (seen.related, seen.is_merge_known, seen.reply_recipients) == ([], True, 1)


def test_relations_that_the_bridge_left_out_make_the_recipients_unknown() -> None:
    def recipients(omitted: int) -> int | None:
        return mapper._recipients(
            Ticket.model_construct(related=[], related_omitted=omitted, collaborator_count=1)
        )

    assert (recipients(0), recipients(1)) == (2, None)


def test_after_a_merge_two_people_get_the_answer() -> None:
    w = wire()
    parent, child = w.add("parent"), w.add("child")
    rows = w.emulator.desk.store.rows["ticket"]
    rows[int(parent)]["related"] = [{"ticket_id": int(child), "relation": "merged_from"}]
    rows[int(parent)]["collaborators"] = [rows[int(child)]["user_id"] + 1]
    rows[int(child)]["related"] = [{"ticket_id": int(parent), "relation": "merged_into"}]
    seen, other = read(w, parent), read(w, child)
    assert [(r.ticket_id, r.number) for r in seen.related] == [(child, other.number)]
    assert seen.reply_recipients == 2
    assert [(r.relation, r.number) for r in other.related] == [("merged_into", seen.number)]
    assert other.reply_recipients is None  # an answer belongs to the other ticket


# ------------------------------------------------------------------ access scopes

SCOPES = {"1": "support", "2": "sales", "3": "support"}


def merged(w: Wired, relation: str, *departments: int) -> list[str]:
    """Tickets in these departments, all merged with the first ticket."""
    rows = w.emulator.desk.store.rows["ticket"]
    ids = [w.add(f"other-{n}") for n in range(len(departments))]
    for ticket, department in zip(ids, departments, strict=True):
        rows[int(ticket)]["department_id"] = department
    w.row["related"] = [{"ticket_id": int(i), "relation": relation} for i in ids]
    return ids


def test_a_merged_ticket_of_another_scope_is_only_counted() -> None:
    """Its number would tell a reader of ``support`` about a ticket of ``sales``."""
    w = wire(department_scopes=SCOPES)
    _, same = merged(w, "merged_from", 2, 3)
    seen = read(w, w.ticket)
    assert [r.ticket_id for r in seen.related] == [same]
    assert (seen.related_omitted, seen.is_merge_known) == (1, False)


def test_a_department_without_a_scope_is_another_scope() -> None:
    w = wire(department_scopes={"1": "support"})
    merged(w, "merged_from", 2)
    seen = read(w, w.ticket)
    assert (seen.related, seen.related_omitted) == ([], 1)


def test_two_departments_without_a_scope_are_not_the_same_scope() -> None:
    w = wire(department_scopes={"3": "support"})
    merged(w, "merged_from", 2)
    seen = read(w, w.ticket)
    assert (seen.related, seen.related_omitted) == ([], 1)


def test_the_hidden_parent_still_makes_the_recipients_unknown() -> None:
    w = wire(department_scopes=SCOPES)
    merged(w, "merged_into", 2)
    seen = read(w, w.ticket)
    assert (seen.related, seen.related_omitted) == ([], 1)
    assert (seen.is_merge_known, seen.reply_recipients) == (False, None)


def test_more_merged_tickets_than_are_read_are_counted() -> None:
    w = wire(department_scopes=SCOPES)
    ids = merged(w, "merged_from", 1, 1, 1, 1, 1)
    w.row["related"].append({"ticket_id": int(w.add("linked")), "relation": "linked"})
    seen = read(w, w.ticket)
    assert [r.ticket_id for r in seen.related if r.relation != "linked"] == ids[:3]
    assert (len(seen.related), seen.related_omitted) == (4, 2)


@pytest.mark.parametrize("scopes", [SCOPES, {}])
def test_a_merged_ticket_that_cannot_be_read(scopes: dict[str, str]) -> None:
    """Without a table of scopes the rights of the bot decide, as before: shown by its id."""
    broken: list[str] = []

    def transport(emulator: BridgeEmulator, key: str) -> httpx.AsyncClient:
        def handle(request: httpx.Request) -> httpx.Response:
            if broken and request.url.path.endswith(f"/tickets/{broken[0]}"):
                return httpx.Response(500, html="error")
            return emulator.handle(request)

        http = emulator.http(key)
        return httpx.AsyncClient(
            transport=httpx.MockTransport(handle), base_url=http.base_url, headers=http.headers
        )

    w = wire(department_scopes=scopes, transport=transport)
    broken += merged(w, "merged_from", 1)
    seen = read(w, w.ticket)
    shown = [] if scopes else [(broken[0], None)]
    assert [(r.ticket_id, r.number) for r in seen.related] == shown
    assert seen.related_omitted == (1 if scopes else 0)


def test_the_long_form_of_a_ticket_hides_the_same() -> None:
    w = wire(department_scopes=SCOPES)
    hidden = merged(w, "merged_from", 2)[0]
    w.row["custom_fields"] = {"Note": "x" * 5000}
    whole = read(w, w.ticket).untrimmed
    assert whole is not None and hidden not in [r.ticket_id for r in whole.related]
    assert (whole.related_omitted, whole.is_merge_known) == (1, False)
