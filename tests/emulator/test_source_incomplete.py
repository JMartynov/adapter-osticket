"""Issue #28: the connector says when it could not read the whole ticket (adapter API 1.5)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from emulated import file, wire
from pydantic import ValidationError
from saf_adapter_sdk import CanonicalTicketBundle
from saf_adapter_sdk.trimming import trim_bundle
from saf_core.config import PolicyFile
from saf_core.guardrails.rule_text import field_signals, for_rules
from saf_core.guardrails.text_rules import TICKET_INCOMPLETE
from saf_core.policy.topics import detect_stop_topics

from saf_adapter_osticket.config import OsTicketSettings
from saf_adapter_osticket.emulator.model import Role
from saf_adapter_osticket.emulator.text import MAX_ANSWER_CHARS
from saf_adapter_osticket.mapper import HOW_TO_SHOW, MAX_SHOWN_ENTRIES, OMITTED_FIELDS

CUSTOMER = Role("client", ("user", 1))


LEAST = {"max_messages": 200}


def read(*bodies: str, **settings: Any) -> CanonicalTicketBundle:
    """A ticket with these messages, as the connector returns it."""
    w = wire(**settings)
    ticket = w.add("read")
    row = w.emulator.desk.store.rows["ticket"][int(ticket)]
    for body in bodies:
        w.emulator.desk.add_entry(row, CUSTOMER, body)
    return asyncio.run(w.adapter.get_ticket_bundle(ticket))


def marks(bundle: CanonicalTicketBundle) -> set[bool]:
    return {b.is_source_incomplete for b in (bundle, bundle.untrimmed) if b is not None}


def test_a_ticket_that_was_read_completely_is_not_marked() -> None:
    bundle = read("Short", "a" * MAX_ANSWER_CHARS)
    assert marks(bundle) == {False}


@pytest.mark.parametrize("limit", [200, 300, 2000])
@pytest.mark.parametrize(("extra", "incomplete"), [(0, False), (1, True)])
def test_more_messages_than_the_connector_reads(limit: int, extra: int, incomplete: bool) -> None:
    # The new ticket has one message already.
    bundle = read(*["More"] * (limit - 1 + extra), max_messages=limit)
    assert marks(bundle) == {incomplete}
    assert len((bundle.untrimmed or bundle).entries) == limit


def test_the_rules_read_messages_that_the_model_does_not_get() -> None:
    bundle = read("I want a refund", *["More"] * MAX_SHOWN_ENTRIES)
    whole, gap = for_rules(bundle)
    assert gap is None and any("refund" in e.body for e in whole.entries)
    assert not any("refund" in e.body for e in bundle.entries)


def test_the_model_gets_the_same_with_every_setting() -> None:
    def shown(limit: int) -> dict[str, Any]:
        w = wire(max_messages=limit)
        first = {"kind": "client", "body": "Old", "created_at": "2026-12-01T09:00:00Z"}
        ticket = w.add("read", entries=[{**first, "files": [file("old.txt")]}])
        row = w.emulator.desk.store.rows["ticket"][int(ticket)]
        for number in range(MAX_SHOWN_ENTRIES + 50):
            # Of the same time, so that the test does not depend on the clock.
            at = "2026-12-02T09:00:00Z"
            w.emulator.desk.add_entry(row, CUSTOMER, f"Message {number}", created_at=at)
        bundle = asyncio.run(w.adapter.get_ticket_bundle(ticket))
        changing = {"is_source_incomplete", "version_token", "created_at", "updated_at"}
        return bundle.model_dump(exclude=changing)

    assert shown(200) == shown(2000)
    assert shown(2000)["attachments"] == []


def test_a_long_ticket_is_trimmed_only_from_the_shown_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Trimming all 2,000 took half a minute (measured in #28)."""
    given: list[CanonicalTicketBundle] = []

    def trim(bundle: CanonicalTicketBundle) -> CanonicalTicketBundle:
        given.append(bundle)
        return trim_bundle(bundle)

    monkeypatch.setattr("saf_adapter_osticket.adapter.trim_bundle", trim)
    bundle = read(*["More"] * 500)
    assert [len(b.entries) for b in given] == [MAX_SHOWN_ENTRIES]
    assert len(bundle.entries) + bundle.older_entries_omitted == 501
    assert bundle.untrimmed is not None and len(bundle.untrimmed.entries) == 501


@pytest.mark.parametrize("value", [0, 199, 2001])
def test_the_setting_has_limits(value: int) -> None:
    with pytest.raises(ValidationError):
        OsTicketSettings.model_validate({"max_messages": value})
    assert OsTicketSettings().max_messages == 2000


def test_a_message_that_the_bridge_cut() -> None:
    bundle = read("a" * MAX_ANSWER_CHARS + " refund", "Thank you")
    assert marks(bundle) == {True}
    assert for_rules(bundle)[1] == TICKET_INCOMPLETE


def test_the_oldest_message_is_the_missing_one() -> None:
    bundle = read("I want a refund", *["More"] * 200, **LEAST)
    whole = bundle.untrimmed or bundle
    assert not any("refund" in e.body for e in whole.entries)
    assert for_rules(bundle)[1] == TICKET_INCOMPLETE


def test_trimming_for_the_model_alone_is_no_missing_text() -> None:
    """The rules still read everything, so nobody has to look at the ticket for this."""
    bundle = read(*["word " * 300] * 60)
    assert trim_bundle(bundle).untrimmed is not None
    assert marks(bundle) == {False}
    assert for_rules(bundle)[1] is None


def with_fields(fields: dict[str, str], **given: Any) -> CanonicalTicketBundle:
    w = wire(**given)
    return asyncio.run(w.adapter.get_ticket_bundle(w.add("fields", fields=fields)))


@pytest.mark.parametrize(
    ("settings", "incomplete"),
    [({}, True), ({"omitted_fields": "person"}, True), ({"omitted_fields": "hint"}, False)],
)
def test_fields_that_are_not_sent_are_counted(settings: dict[str, str], incomplete: bool) -> None:
    given = {"product": "Cloud", "internal_remark": "Please refund it"}
    bundle = with_fields(given, **settings)
    assert bundle.custom_fields == {OMITTED_FIELDS: f"1. {HOW_TO_SHOW}", "product": "Cloud"}
    assert marks(bundle) == {incomplete}
    assert "refund" not in repr(bundle) and "remark" not in repr(bundle)


def test_the_number_is_not_cut_with_many_fields() -> None:
    many = {f"field{n}": "value" for n in range(30)} | {"internal_remark": "Text"}
    bundle = with_fields(many)
    note = f"1. {HOW_TO_SHOW}"
    assert bundle.custom_fields[OMITTED_FIELDS] == note
    assert bundle.untrimmed and bundle.untrimmed.custom_fields[OMITTED_FIELDS] == note


@pytest.mark.parametrize(
    ("fields", "faults"),
    [
        ({"product": "Cloud"}, ()),
        ({"product": "Cloud", "internal_remark": ""}, ()),
        ({"internal_remark": "x"}, ("contract_1_0",)),
    ],
)
def test_no_number_without_a_field_or_with_an_older_plugin(
    fields: dict[str, str], faults: tuple[str, ...]
) -> None:
    bundle = with_fields(fields, faults=faults)
    assert OMITTED_FIELDS not in bundle.custom_fields
    assert marks(bundle) == {False}


def test_the_note_about_left_out_fields_is_no_request() -> None:
    """The core's rules read all fields, so the connector's own words must not trigger them."""
    signals = field_signals(with_fields({"internal_remark": "Text"}))
    policy = PolicyFile()
    assert HOW_TO_SHOW in signals.text
    assert not detect_stop_topics(signals.text, policy.topic_keywords, policy.stop_topics_high)
    assert not (signals.prompt_injection or signals.redactions)
