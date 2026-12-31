"""Texts whose end is missing in osTicket (contract 1.3): the reader learns it from the text itself.

osTicket keeps articles, canned responses and form answers in columns of 65,535 bytes. A longer text
loses its end there without an error."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any, TypeVar

import pytest
from emulated import RUN, Wired, emulator_with, wire
from saf_adapter_sdk import CanonicalTicketBundle, ReplyNotPossibleError
from saf_core.config import PolicyFile
from saf_core.guardrails.rule_text import field_signals, for_rules
from saf_core.guardrails.text_rules import TICKET_INCOMPLETE
from saf_core.policy.topics import detect_stop_topics

from saf_adapter_osticket.emulator import text
from saf_adapter_osticket.mapper import INCOMPLETE

T = TypeVar("T")
#: The oldest plugin of all, and the last one that does not send the marks.
OLDER = ("contract_1_0", "contract_1_2")
FULL = text.COLUMN_BYTES
LONG = "a" * FULL + " last words"


def run(call: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(call)


def with_long_texts(w: Wired) -> Wired:
    """An article and a canned response that fit, and one of each that does not."""
    at = "2026-12-01T09:00:00Z"
    long = {"short": "Open the profile page.", "long": f"<p>{LONG}</p>"}
    body = {
        "run_id": RUN,
        "knowledge": [
            {"key": k, "question": k, "answer": v, "visibility": "public", "updated_at": at}
            for k, v in long.items()
        ],
        "templates": [{"key": k, "title": k, "body": v, "updated_at": at} for k, v in long.items()],
    }

    async def seed() -> int:
        async with w.emulator.http("test") as http:
            return (await http.post("/__test__/seed", json=body)).status_code

    assert run(seed()) == 200
    return w


@pytest.mark.parametrize(
    ("stored", "is_full"),
    [("a" * (FULL - 4), False), ("a" * (FULL - 3), True), ("a" * FULL, True)]
    # A column that somebody has made larger did not cut this text.
    + [("a" * (FULL + 1), False)],
)
def test_a_full_column(stored: str, is_full: bool) -> None:
    assert text.is_column_full(stored) is is_full


@pytest.mark.parametrize("letter", ["a", "\u00e4", "\u20ac"])
def test_the_column_is_cut_at_a_whole_character(letter: str) -> None:
    kept = text.column(letter * 70_000)
    assert set(kept) == {letter} and text.is_column_full(kept)
    assert text.column("short") == "short"


def test_a_cut_article_and_response_begin_with_the_mark() -> None:
    """At the beginning: the server shows a model only the first part of a long article."""
    w = with_long_texts(wire())
    short, long = (a.body for a in run(w.adapter.list_knowledge()))
    assert short == "Open the profile page."
    assert long.startswith(f"{INCOMPLETE}\naaa") and "last words" not in long
    short, long = (t.body for t in run(w.adapter.list_templates()))
    assert short == "Open the profile page."
    assert long.startswith(f"{INCOMPLETE}\naaa") and "last words" not in long


@pytest.mark.parametrize("older", OLDER)
def test_an_older_plugin_still_works_but_cannot_say_it(older: str) -> None:
    w = with_long_texts(wire([older]))
    number = w.add("long", subject=LONG, fields={"product": LONG})
    found = [a.body for a in run(w.adapter.list_knowledge())]
    found += [t.body for t in run(w.adapter.list_templates())]
    bundle = run(w.adapter.get_ticket_bundle(number))
    assert len(found) == 4 and not bundle.is_source_incomplete
    assert INCOMPLETE not in repr([found, bundle])


def test_the_contract_of_the_older_plugins() -> None:
    async def contract(*faults: str) -> str:
        async with emulator_with(faults=faults).http() as http:
            return str((await http.get("/health")).json()["contract"])

    assert [run(contract(*f)) for f in ((), OLDER[1:], OLDER[:1])] == ["1.3", "1.2", "1.0"]


def bundle_of(**given: Any) -> CanonicalTicketBundle:
    w = wire()
    return run(w.adapter.get_ticket_bundle(w.add("long", **given)))


def test_a_cut_field_is_marked_and_needs_a_person() -> None:
    bundle = bundle_of(fields={"product": LONG, "short": "Cloud"})
    whole = bundle.untrimmed
    assert whole is not None
    assert whole.custom_fields["product"].startswith(f"{INCOMPLETE} aaa")
    assert bundle.custom_fields["product"] == f"{INCOMPLETE} (left out: {FULL} characters)"
    assert bundle.custom_fields["short"] == whole.custom_fields["short"] == "Cloud"
    assert bundle.is_source_incomplete and whole.is_source_incomplete
    assert for_rules(bundle)[1] == TICKET_INCOMPLETE


def test_a_cut_subject_is_marked_and_needs_a_person() -> None:
    bundle = bundle_of(subject=LONG)
    assert bundle.subject.startswith(f"{INCOMPLETE} aaa")
    assert bundle.is_source_incomplete
    assert for_rules(bundle)[1] == TICKET_INCOMPLETE


def test_a_cut_subject_is_marked_in_lists_too() -> None:
    w = wire()
    w.add("long", subject=LONG)
    (other,) = run(w.adapter.list_customer_tickets(w.ticket, 5))
    assert other.subject.startswith(INCOMPLETE)


@pytest.mark.parametrize("given", [{"subject": LONG}, {"fields": {"product": LONG}}])
def test_no_reply_to_a_ticket_whose_text_is_not_complete(given: dict[str, Any]) -> None:
    w = wire(replies=True)
    with pytest.raises(ReplyNotPossibleError, match="conversation_too_long"):
        run(w.adapter.get_reply_context(w.add("long", **given)))


def test_the_mark_is_no_request() -> None:
    """The core's rules read all fields, so the connector's own words must not trigger them."""
    signals = field_signals(bundle_of(fields={"product": LONG}))
    policy = PolicyFile()
    assert INCOMPLETE in signals.text
    assert not detect_stop_topics(signals.text, policy.topic_keywords, policy.stop_topics_high)
    assert not (signals.prompt_injection or signals.redactions)
