"""Reading, notes, attachments, search. Made-up data on the emulator."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any, TypeVar

import pytest
from emulated import FILE, VERSIONS, Wired, file, seed_ticket, wire
from saf_adapter_sdk import (
    CapabilityNotSupportedError,
    MetadataPatch,
    NotFoundError,
    RateLimitError,
    SilentWriteFailureError,
    StaleContextError,
    TransientNetworkError,
    ValidationAdapterError,
    WriteTimeoutUnknownOutcome,
)

from saf_adapter_osticket.emulator.model import Role
from saf_adapter_osticket.mapper import MAX_ATTACHMENTS, MAX_FIELD_CHARS, NO_SCOPE

T = TypeVar("T")
CID = "saf-test-0001"


def run(call: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(call)


# ------------------------------------------------------------------ capabilities


@pytest.mark.parametrize("version", VERSIONS)
def test_capabilities_come_from_the_bridge(version: str) -> None:
    caps = run(wire(version=version).adapter.get_capabilities())
    assert caps.supports_webhooks == "none"
    assert caps.bot_actor_ref == "staff:7"
    assert not (caps.supports_customer_replies or caps.metadata_apply_fields)
    assert caps.supports_ticket_finder and not caps.supports_customer_context
    degree = any(a <= 0xB0 <= b for a, b in caps.unstorable_characters)
    assert degree == (version in ("1.18.5", "1.17.9"))
    assert caps.helpdesk_plugin_version == "0.0.0-emulator"


def test_no_customer_context(wired: Wired) -> None:
    bundle = run(wired.adapter.get_ticket_bundle(wired.ticket))
    assert run(wired.adapter.get_customer_context(bundle)) is None


# ------------------------------------------------------------------ tickets


def test_long_ticket_is_read_in_pages_and_counted() -> None:
    w = wire(max_messages=200)
    entries = [
        {"kind": "client", "body": f"Line {n}", "created_at": "2026-12-23T09:00:00Z"}
        for n in range(250)
    ]
    long = w.add("long", entries=entries)
    bundle = run(w.adapter.get_ticket_bundle(long))
    whole = bundle.untrimmed or bundle
    assert len(whole.entries) == 200 and whole.older_entries_omitted == 50
    assert whole.entries[-1].body == "Line 249"
    assert len(bundle.entries) + bundle.older_entries_omitted == 250


def test_ticket_that_changes_between_two_pages_is_read_again() -> None:
    w = wire()
    entries = [
        {"kind": "client", "body": f"Line {n}", "created_at": "2026-12-23T09:00:00Z"}
        for n in range(150)
    ]
    long = w.add("long", entries=entries)
    changed: list[Any] = []

    def between(call: Any) -> Any:
        if not changed:
            changed.append(w.emulator.desk.customer_message(w.emulator._find(long), "New", 1))
        return w.emulator._entries(call)

    for index, (pattern, methods) in enumerate(w.emulator._routes):
        if pattern.pattern.endswith("/entries"):
            w.emulator._routes[index] = (pattern, {"GET": (methods["GET"][0], between)})
    bundle = run(w.adapter.get_ticket_bundle(long))
    assert (bundle.untrimmed or bundle).entries[-1].body == "New"
    assert bundle.version_token == run(w.adapter.get_ticket_version(long))


def test_an_edited_entry_keeps_its_place(wired: Wired) -> None:
    desk = wired.emulator.desk
    desk.add_entry(
        wired.row, Role("client", ("user", 1)), "Edited", created_at="2020-01-01T00:00:00Z"
    )
    bundle = run(wired.adapter.get_ticket_bundle(wired.ticket))
    assert [e.body for e in bundle.entries] == ["Edited", "It does not start."]


def test_customer_and_staff_with_the_same_number_are_different(wired: Wired) -> None:
    """Otherwise a message of customer 7 would count as the bot's own."""
    wired.emulator.desk.add_entry(wired.row, Role("client", ("user", 7)), "Hi")
    entry = run(wired.adapter.get_ticket_bundle(wired.ticket)).entries[-1]
    bot = run(wired.adapter.get_capabilities()).bot_actor_ref
    assert entry.author_ref == "user:7" != bot and not entry.is_agent_action


def test_text_cut_by_the_bridge_is_marked(wired: Wired) -> None:
    wired.emulator.desk.add_entry(wired.row, Role("client", ("user", 1)), "x" * 100_001)
    bundle = run(wired.adapter.get_ticket_bundle(wired.ticket))
    assert bundle.untrimmed is not None
    assert bundle.untrimmed.entries[-1].body.endswith("The end is missing here.]")


def test_a_hundred_related_tickets_and_the_rest_counted() -> None:
    """The connector cuts itself: 150 would make the whole ticket unreadable."""
    w = wire(["many_related"])
    linked, merged = int(w.add("linked")), int(w.add("merged"))
    w.row["related"] = [
        {"ticket_id": linked, "relation": "linked"},
        {"ticket_id": merged, "relation": "merged_into"},
    ]
    bundle = run(w.adapter.get_ticket_bundle(w.ticket))
    whole = bundle.untrimmed or bundle
    assert len(whole.related) == 100 and whole.related_omitted == 52
    assert (whole.related[0].ticket_id, whole.related[0].relation) == (str(merged), "merged_into")


def test_scope_of_a_department() -> None:
    assert run(wire().adapter.get_ticket_bundle("1")).acl_scope is None
    known = wire(department_scopes={"1": "support"})
    assert run(known.adapter.get_ticket_bundle("1")).acl_scope == "support"
    other = wire(department_scopes={"2": "sales"})
    assert run(other.adapter.get_ticket_bundle("1")).acl_scope == NO_SCOPE


@pytest.mark.parametrize("ticket_id", ["0", "-1", "1/../2", "1?x=1", "", "٣", "1\n"])
def test_only_a_number_becomes_part_of_an_address(wired: Wired, ticket_id: str) -> None:
    with pytest.raises(NotFoundError):
        run(wired.adapter.get_ticket_bundle(ticket_id))
    assert wired.emulator.requests == []


def test_changes_since_a_time_and_with_a_cursor() -> None:
    w = wire(changes_since="2026-01-01T00:00:00Z")
    old = w.add("old", created_at="2020-01-01T00:00:00Z", entries=[_old_entry()])

    async def seen(cursor: str | None) -> tuple[set[str], str | None]:
        batch = await w.adapter.pull_changes(cursor)
        return {i.ticket_id for i in batch.items}, batch.next_cursor

    first, cursor = run(seen(None))
    assert first == {w.ticket}
    w.emulator.desk.customer_message(w.emulator._find(old), "New", 1)
    again, _ = run(seen(cursor))
    assert old in again


def _old_entry() -> dict[str, str]:
    return {"kind": "client", "body": "Old", "created_at": "2020-01-01T00:00:00Z"}


def test_changes_come_in_pages_without_a_gap() -> None:
    w = wire()
    ids = {w.ticket, *(w.add(f"t{n}") for n in range(230))}

    async def drain() -> list[str]:
        found, cursor, more = [], None, True
        while more:
            batch = await w.adapter.pull_changes(cursor)
            found += [i.ticket_id for i in batch.items]
            cursor, more = batch.next_cursor, batch.has_more
        return found

    found = run(drain())
    assert set(found) == ids and len(found) == len(ids)


def test_a_ticket_marked_as_deleted_does_not_exist(wired: Wired) -> None:
    desk = wired.emulator.desk
    desk.directory["statuses"].append({"id": 9, "name": "Deleted", "state": "deleted"})
    wired.row["status_id"] = 9
    with pytest.raises(NotFoundError):
        run(wired.adapter.get_ticket_bundle(wired.ticket))


def test_events_name_what_osticket_recorded(wired: Wired) -> None:
    desk = wired.emulator.desk
    desk.add_event(wired.row, "transferred", ("staff", 5), field="department", new_value="3")
    desk.add_event(wired.row, "overdue", ("system", None))
    created, first, second = run(wired.adapter.list_audit_events(wired.ticket))
    assert (created.event_type, created.field, created.new_value) == ("other", "created", None)
    assert (first.event_type, first.field) == ("group_transfer", "department")
    assert first.old_value is None
    assert (second.event_type, second.field, second.actor_ref) == ("other", "overdue", "system")


# ------------------------------------------------------------------ notes


def test_note_is_one_request_with_the_version(wired: Wired) -> None:
    async def go() -> None:
        version = await wired.adapter.get_ticket_version(wired.ticket)
        done = await wired.adapter.add_internal_note(wired.ticket, "Text", CID, version)
        assert done.new_version == await wired.adapter.get_ticket_version(wired.ticket) != version
        assert not done.text_changed

    run(go())
    assert wired.posts("/notes") == 1


def test_repeat_finds_the_first_note_although_the_version_changed(wired: Wired) -> None:
    async def go() -> None:
        version = await wired.adapter.get_ticket_version(wired.ticket)
        first = await wired.adapter.add_internal_note(wired.ticket, "Text", CID, version)
        again = await wired.adapter.add_internal_note(wired.ticket, "Text", CID, version)
        assert again.already_existed and again.note_id == first.note_id

    run(go())
    assert wired.emulator.notes_stored == {1: 1}


@pytest.mark.parametrize("old", ["v1-" + "0" * 32, "2026-12-23", ""])
def test_old_version_stores_nothing(wired: Wired, old: str) -> None:
    with pytest.raises(StaleContextError):
        run(wired.adapter.add_internal_note(wired.ticket, "Text", CID, old))
    assert wired.emulator.notes_stored == {}


@pytest.mark.parametrize("length", [64, 65, 128])
def test_long_correlation_id(wired: Wired, length: int) -> None:
    cid = "saf-" + "a" * (length - 4)
    run(wired.adapter.add_internal_note(wired.ticket, "Text", cid))
    assert run(wired.adapter.find_note_by_correlation_id(wired.ticket, cid)) is not None
    assert run(wired.adapter.list_note_correlation_ids(wired.ticket)) == [cid]


@pytest.mark.parametrize("cid", ["short", "a" * 129, "has space here", "saf-0001\n", "x' OR '1"])
def test_wrong_correlation_id_is_refused_before_a_request(wired: Wired, cid: str) -> None:
    with pytest.raises(ValidationAdapterError):
        run(wired.adapter.add_internal_note(wired.ticket, "Text", cid))
    assert wired.emulator.requests == []
    assert run(wired.adapter.find_note_by_correlation_id(wired.ticket, cid)) is None


@pytest.mark.parametrize(
    ("version", "text", "stored", "changed"),
    [
        ("1.18.5", "At 20° \u00abhere\u00bb", 'At 20 degrees "here"', True),
        ("1.16.6", "At 20° \u00bbhere", "At 20° \u00bbhere", False),
        ("1.17.9", "Fine \U0001f600 \u00a9", "Fine (smile) (c)", True),
        ("1.18.1", "a\x00b\x1b[0m\r\nc", "ab[0m\nc", True),
        ("1.18.5", "a\r\nb\n\n\n\nc\n", "a\nb\n\nc", False),
    ],
)
def test_text_that_osticket_cannot_keep(
    version: str, text: str, stored: str, changed: bool
) -> None:
    w = wire(version=version)
    done = run(w.adapter.add_internal_note(w.ticket, text, CID))
    assert done.text_changed is changed
    assert run(w.adapter.get_ticket_bundle(w.ticket)).entries[-1].body == stored


@pytest.mark.parametrize("text", ["", " \n ", "\x00", "\U0001f9ff", "&" * 13_000])
def test_a_note_without_text_or_too_long_is_refused(wired: Wired, text: str) -> None:
    with pytest.raises(ValidationAdapterError):
        run(wired.adapter.add_internal_note(wired.ticket, text, CID))
    assert wired.emulator.notes_stored == {}


@pytest.mark.parametrize("fault", ["html_after_commit", "internal_error_after_commit"])
def test_broken_answer_after_a_write_is_an_unknown_outcome(fault: str) -> None:
    """PHP can fail after the note was stored, so nothing is sent a second time."""
    w = wire([fault])
    with pytest.raises(WriteTimeoutUnknownOutcome):
        run(w.adapter.add_internal_note(w.ticket, "Text", CID))
    assert w.posts("/notes") == 1 and w.emulator.notes_stored == {1: 1}
    assert run(w.adapter.find_note_by_correlation_id(w.ticket, CID)) is not None


def test_lost_request_is_unknown_and_not_found() -> None:
    w = wire(["write_timeout_before_commit"])
    with pytest.raises(WriteTimeoutUnknownOutcome):
        run(w.adapter.add_internal_note(w.ticket, "Text", CID))
    assert run(w.adapter.find_note_by_correlation_id(w.ticket, CID)) is None
    assert w.posts("/notes") == 1


def test_acknowledged_but_missing_note() -> None:
    with pytest.raises(SilentWriteFailureError):
        w = wire(["silent_200_no_persist"])
        run(w.adapter.add_internal_note(w.ticket, "Text", CID))


def test_busy_ticket_is_a_rate_limit_and_not_repeated() -> None:
    w = wire(["busy"])
    with pytest.raises(RateLimitError) as caught:
        run(w.adapter.add_internal_note(w.ticket, "Text", CID))
    assert caught.value.retry_after_sec == 2 and w.posts("/notes") == 1


def test_missing_bridge_stores_nothing() -> None:
    w = wire(["bridge_missing"])
    with pytest.raises(ValidationAdapterError, match="bridge not available"):
        run(w.adapter.add_internal_note(w.ticket, "Text", CID))


def test_html_instead_of_json_is_not_repeated_in_error_or_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    w = wire(["html_answers"])
    with pytest.raises(ValidationAdapterError) as caught:
        run(w.adapter.get_ticket_bundle(w.ticket))
    assert "secret detail" not in f"{caught.value} {caplog.text}"


def test_merged_ticket_takes_no_note_and_names_the_parent(wired: Wired) -> None:
    child = int(wired.add("child"))
    rows = wired.emulator.desk.store.rows["ticket"]
    rows[child] |= {"merged_into": 1, "related": [{"ticket_id": 1, "relation": "merged_into"}]}
    with pytest.raises(ValidationAdapterError, match="ticket_merged"):
        run(wired.adapter.add_internal_note(str(child), "Text", CID))
    related = run(wired.adapter.get_ticket_bundle(str(child))).related
    assert [(r.ticket_id, r.relation) for r in related] == [("1", "merged_into")]


def test_logs_hold_neither_texts_nor_ids_nor_keys(
    wired: Wired, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    ticket = wired.add("known", customer={"email": "a@run00001.example.test", "name": "Known"})
    run(wired.adapter.add_internal_note(ticket, "private words", CID))
    run(wired.adapter.find_ticket_id("100007"))
    assert "/tickets/{id}/notes" in caplog.text
    private = {"text": "private words", "number": "100007", "address": "@"}
    shown = [n for n, v in (private | wired.emulator.keys).items() if v in caplog.text]
    assert shown == []  # names only: a failure must not print a key


def test_a_file_over_the_limit_is_refused(wired: Wired) -> None:
    ticket = wired.add("file", field_files={"upload": [file("a.txt")]})
    found = run(wired.adapter.get_ticket_bundle(ticket)).attachments[0].attachment_id

    async def download() -> int:
        async with wired.emulator.http() as http:
            answer = await http.get(f"/attachments/{found}")
            return answer.status_code

    assert run(download()) == 200
    wired.emulator.max_attachment_bytes = 1
    assert run(download()) == 413


# ------------------------------------------------------------------ attachments


def test_attachment_of_an_entry_and_of_a_form_field() -> None:
    w = wire(attachment_downloads_enabled=True)
    entry = {**seed_ticket("x").model_dump(mode="json")["entries"][0], "files": [file("a.log")]}
    ticket = w.add("files", entries=[entry], field_files={"screenshot": [file("b\u202egnp.txt")]})
    bundle = run(w.adapter.get_ticket_bundle(ticket))
    assert [a.filename for a in bundle.attachments] == ["b gnp.txt", "a.log"][::-1]
    named = {i for e in bundle.entries for i in e.attachment_ids}
    assert named == {bundle.attachments[0].attachment_id}

    async def content(number: str) -> bytes:
        stream = await w.adapter.download_attachment_stream(number)
        assert stream is not None
        return b"".join([part async for part in stream])

    assert all(run(content(a.attachment_id)) == FILE for a in bundle.attachments)
    with pytest.raises(NotFoundError):
        run(content("999"))
    with pytest.raises(NotFoundError):
        run(content("../health"))


def test_downloads_are_off_by_default(wired: Wired) -> None:
    assert run(wired.adapter.download_attachment_stream("1")) is None


def test_many_files_and_fields_stay_visible_for_the_rules() -> None:
    w = wire()
    entry = seed_ticket("x").model_dump(mode="json")["entries"][0]
    files = [file(f"{n}.log", b"x") for n in range(15)]
    fields = {f"field{n}": "v" * 300 for n in range(30)}
    ticket = w.add("files", entries=[{**entry, "files": files}], fields=fields)
    bundle = run(w.adapter.get_ticket_bundle(ticket))
    assert len(bundle.attachments) == MAX_ATTACHMENTS and len(bundle.custom_fields) == 20
    assert bundle.untrimmed is not None
    assert len(bundle.untrimmed.attachments) == 15 and bundle.untrimmed.custom_fields == fields


@pytest.mark.parametrize("value", ["4111 1111 1111 1111", "jane.doe@" + "example.test"])
def test_a_long_field_or_file_name_shows_no_part_of_a_value(value: str) -> None:
    """The core cannot recognise half a card number, so nothing is cut here."""
    entry = seed_ticket("x").model_dump(mode="json")["entries"][0]
    for shift in range(len(value) + 2):
        lead = "w" * (MAX_FIELD_CHARS - shift) + " "
        name = "n" * (120 - shift) + f" {value}.png"
        w = wire()
        files = [file(name, b"x"), file("short.log", b"x")]
        ticket = w.add(
            "files",
            entries=[{**entry, "files": files}],
            fields={"about": f"{lead}{value} end", "short": value},
        )
        bundle = run(w.adapter.get_ticket_bundle(ticket))
        shown = [a.filename for a in bundle.attachments]
        assert shown == [f"long name, {len(name)} characters.png", "short.log"]
        size = len(lead) + len(value) + 4
        assert bundle.custom_fields == {"about": f"(left out: {size} characters)", "short": value}
        assert bundle.untrimmed is not None  # the core masks the whole text
        assert bundle.untrimmed.attachments[0].filename == name


def test_the_rules_get_all_of_a_text_cut_by_the_bridge(wired: Wired) -> None:
    text = "x" * 99_900 + " I want a refund" + "x" * 100
    wired.emulator.desk.add_entry(wired.row, Role("client", ("user", 1)), text)
    bundle = run(wired.adapter.get_ticket_bundle(wired.ticket))
    assert bundle.untrimmed is not None
    assert "I want a refund" in bundle.untrimmed.entries[-1].body
    assert "refund" not in bundle.entries[-1].body


# ------------------------------------------------------------------ search


def test_number_is_never_guessed(wired: Wired) -> None:
    number = wired.row["number"]
    assert run(wired.adapter.find_ticket_id(number)) == wired.ticket
    other = wired.emulator.desk.store.rows["ticket"][int(wired.add("same"))]
    other["number"] = number
    assert run(wired.adapter.find_ticket_id(number)) is None
    assert run(wired.adapter.find_ticket_id("9" * 21)) is None


def test_other_tickets_of_customer_and_organisation(wired: Wired) -> None:
    same = wired.add("same")
    colleague = {"email": "customer-b@run00001.example.test", "name": "B"}
    near = wired.add("near", customer={**colleague, "organization": "Synthetic Company"})
    wired.add("far", customer={"email": "customer-c@run00001.example.test", "name": "C"})
    found = run(wired.adapter.list_customer_tickets(wired.ticket, 5000))
    assert [(t.ticket_id, t.same_customer) for t in found] == [(same, True), (near, False)]


# ------------------------------------------------------------------ dry run


def test_update_metadata_only_compares_the_version(wired: Wired) -> None:
    async def go() -> None:
        version = await wired.adapter.get_ticket_version(wired.ticket)
        patch = MetadataPatch(status_ref="3")
        done = await wired.adapter.update_metadata(wired.ticket, patch, CID, version)
        assert done.dry_run and done.new_version == version
        with pytest.raises(StaleContextError):
            await wired.adapter.update_metadata(wired.ticket, patch, CID, "v1-" + "0" * 32)
        with pytest.raises(CapabilityNotSupportedError):
            await wired.adapter.update_metadata(wired.ticket, patch, CID, version, "apply")
        assert await wired.adapter.get_ticket_version(wired.ticket) == version

    run(go())


def test_server_error_on_a_read_is_repeated_only_a_few_times() -> None:
    w = wire(["server_error"] * 10)
    with pytest.raises(TransientNetworkError):
        run(w.adapter.get_ticket_version(w.ticket))
