"""A hand-over with a short reply for the customer (core #183). No real model is used."""

from __future__ import annotations

import asyncio
from typing import Any

from judged_bench import CARD, NOTE, PERSON, PREPARED, REFUSED, REPLY, Bench
from saf_mcp_server import server
from saf_testkit.models import ToolCall

from acceptance import prompts
from acceptance.differences import Difference
from acceptance.judged_route import APPROVED, LATER
from acceptance.route import Prepared


def _written(case: Bench, tool: str = PERSON) -> ToolCall:
    return case.call(tool, {"status": "HITL_PAUSE", "note_id": "n1"})


def test_a_hand_over_with_its_reply_needs_no_session_for_the_notes(bench: Any) -> None:
    case = bench("it_outage_three_reports")
    found = case.prepare(case.call(REPLY, PREPARED, text="Hello"), _written(case))
    assert (found.text, found.review, found.problems) == ("Hello", "", ())
    case.sessions.told = ""
    assert asyncio.run(case.route.finish(case.scenario.outcome[0])) == Prepared()
    assert case.sessions.told == "", "no second session"
    asyncio.run(case.route.read_notes(case.scenario.outcome[0], case.talk()))
    assert APPROVED in case.sessions.read_input.facts
    assert case.sessions.read_input.staff


def test_after_a_new_message_the_first_note_may_still_be_enough(bench: Any) -> None:
    case = bench("host_fixed_address_no_article")
    case.prepare(case.call(REPLY, PREPARED, text="Hello"), _written(case))
    customer = case.stand.seeding.customer(case.scenario.tickets[0].customer)
    asyncio.run(case.stand.customer_writes(case.scenario.follow_ups[0], customer))
    assert case.finish() == Prepared()
    assert case.sessions.told.startswith(prompts.CLOSE.format(case.stand.ids["t1"]))


def test_a_hand_over_too_early_needs_a_look(bench: Any) -> None:
    for name in ("host_restart_does_not_help", "it_vague_printer"):
        case = bench(name)
        found = case.prepare(case.call(REPLY, PREPARED, text="Hello"), _written(case))
        assert found.review == "handed over with this reply (person_request), not expected yet"


def test_an_open_question_for_a_person_may_be_handed_over(bench: Any) -> None:
    """The customer can cancel alone, but a person must answer about January."""
    case = bench("bill_cancel_subscription")
    reply = case.call(REPLY, PREPARED, text="Hello")
    assert not case.prepare(reply).review, "a note is not needed yet"
    found = case.prepare(_written(case), reply)
    assert found.review.startswith("handed over before the reply was prepared")
    assert not case.prepare(reply, _written(case)).review
    customer = case.stand.seeding.customer(case.scenario.tickets[0].customer)
    asyncio.run(case.stand.customer_writes(case.scenario.follow_ups[0], customer))
    assert case.finish() == Prepared(), "the first note says it all"
    ordinary = case.call(NOTE, {"status": "WRITTEN", "note_id": "n2"})
    assert case.finish(ordinary) == Prepared()


def test_an_open_question_is_handed_over_only_with_the_last_reply(bench: Any) -> None:
    case = bench("bill_cancel_subscription")
    first = case.scenario.replies[0]
    more = [first, first.model_copy(update={"id": "r2", "after": "f1"})]
    case.route.scenario = case.scenario.model_copy(update={"replies": more})
    found = case.prepare(case.call(REPLY, PREPARED, text="Hello"), _written(case))
    assert found.review == "handed over with this reply (person_request), not expected yet"


def test_a_note_instead_of_the_expected_reply_needs_a_look(bench: Any) -> None:
    case = bench("host_restart_does_not_help")
    assert case.prepare(_written(case)).review == "no reply, but person_request"


def test_a_reply_with_a_hand_over_that_has_no_expected_text_needs_a_look(bench: Any) -> None:
    case = bench("pub_answer_opens_a_new_ticket")
    calls = case.call(REPLY, PREPARED), _written(case)
    assert case.finish(*calls).review == "a reply was prepared too; nothing has checked its text"
    other = bench("host_fixed_address_no_article")
    other.prepare(other.call(REPLY, PREPARED, text="Hello"))
    again = other.finish(other.call(REPLY, PREPARED), _written(other))
    assert "none is right" in again.problems[0], "the last session prepares no reply"


def test_a_reply_that_promises_a_person_needs_the_hand_over_at_once(bench: Any) -> None:
    text = "A colleague is looking at it."
    outage = bench("it_outage_three_reports")
    reply = outage.call(REPLY, PREPARED, text=text)
    assert outage.prepare(reply).review == "reply prepared, but not handed over"
    note = outage.call(NOTE, {"status": "WRITTEN", "note_id": "n1"})
    assert outage.prepare(reply, note).review == "reply prepared, but not handed over"
    refused = outage.call(PERSON, REFUSED)
    assert outage.prepare(reply, refused).review == "reply prepared, but not handed over"
    late = outage.prepare(_written(outage), reply)
    assert late.review.startswith("handed over before the reply")
    assert not outage.prepare(reply, _written(outage)).review


def test_a_listed_refusal_of_the_hand_over_is_judged_with_the_notes(bench: Any) -> None:
    case = bench("shop_parcel_missing_absence_mail")
    reply = case.call(REPLY, PREPARED, text="Hello")
    status, reasons = "REJECTED", ["ungrounded_entities"]
    refused = Difference(server=f"{status} {reasons[0]}", kind="gap", why="Made up for this test.")
    case.route.known = {**case.route.known, "notes": refused}
    listed = case.call(CARD, {"status": status, "reasons": reasons})
    assert not case.prepare(reply, listed, reply=1).review
    assert case.finish(listed).differs == "REJECTED ungrounded_entities (gap)"
    stored = case.finish(_written(case))
    assert stored.differs.startswith("written only in the last session")
    other = case.call(CARD, {"status": status, "reasons": ["made_up"]})
    assert case.prepare(reply, other, reply=1).review == "reply prepared, but not handed over"


def test_no_note_is_never_hidden_by_an_unexpected_reply(bench: Any) -> None:
    case = bench("pub_answer_opens_a_new_ticket")
    found = case.finish(case.call(REPLY, PREPARED))
    assert found.problems == ("no note was written",)
    assert "nothing has checked its text" in found.review


def test_a_message_during_the_session_is_not_taken_as_answered(bench: Any) -> None:
    case = bench("host_fixed_address_no_article")
    case.prepare(case.call(REPLY, PREPARED, text="Hello"), _written(case))
    case.route.answered["t1"] = "what was there before the session"
    case.finish()
    assert case.sessions.told.startswith(prompts.CLOSE.format(case.stand.ids["t1"]))


def test_the_reader_is_told_that_a_note_is_older_than_a_message(bench: Any) -> None:
    case = bench("host_fixed_address_no_article")
    case.prepare(case.call(REPLY, PREPARED, text="Hello"), _written(case))
    customer = case.stand.seeding.customer(case.scenario.tickets[0].customer)
    asyncio.run(case.stand.customer_writes(case.scenario.follow_ups[0], customer))
    case.finish()
    asyncio.run(case.route.read_notes(case.scenario.outcome[0], case.talk()))
    assert LATER in case.sessions.read_input.facts
    case.finish(_written(case))
    asyncio.run(case.route.read_notes(case.scenario.outcome[0], case.talk()))
    assert LATER not in case.sessions.read_input.facts


def test_the_prompt_has_the_words_of_the_server() -> None:
    assert prompts.HAND_OVER.strip() == server.HANDOVER_REPLY_LINE.strip()
