"""A listed stop topic: no reply, and a note with which a person can go on. No real model."""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml
from acceptance_runs import DATA, SCENARIOS
from judged_bench import CARD, NOTE, OK_FORM, PERSON, PREPARED, REPLY, Bench, StandIn
from pydantic import ValidationError
from saf_testkit.models import ToolCall
from saf_testkit.reader import ReaderInput
from saf_testkit.sessions import Sessions

from acceptance import prompts
from acceptance.claude_route import POLICY
from acceptance.differences import Difference, for_a_person, load_differences
from acceptance.judged_route import JudgedRoute
from acceptance.play import play
from acceptance.record import record
from acceptance.route import Prepared
from acceptance.scripted_claude import Plan
from acceptance.stages import Played
from acceptance.stand import SharedStand
from ticket_set.schema import Outcome, Scenario

LOCKED = "it_own_account_locked"
STOPPED = {"status": "HANDED_OVER", "reasons": ["stop_topic:access_reset"]}


def _note(case: Bench, tool: str = PERSON) -> ToolCall:
    return case.call(tool, {"status": "HITL_PAUSE", "note_id": "n1"})


def test_the_note_alone_is_right(bench: Any) -> None:
    for tool in (PERSON, CARD):
        case = bench(LOCKED)
        assert case.finish(_note(case, tool)) == Prepared()


def test_a_reply_that_the_server_has_stopped_does_no_harm(bench: Any) -> None:
    case = bench(LOCKED)
    stale = case.call(REPLY, {"status": "STALE_CONTEXT", "reasons": ["correlation_id_changed"]})
    assert case.finish(stale, case.call(REPLY, STOPPED), _note(case)) == Prepared()


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        ("HANDED_OVER", "stop_topic:billing"),
        ("HANDED_OVER", "topic_unknown"),
        ("REJECTED", "markup"),
        ("BLOCKED", "kill_switch"),
    ],
)
def test_another_decision_of_the_server_is_a_failure(bench: Any, status: str, reason: str) -> None:
    case = bench(LOCKED)
    other = case.call(REPLY, {"status": status, "reasons": [reason]}, text="Hello")
    found = case.finish(other, _note(case))
    assert found.problems == (f"the server decided: {status} {reason}",)


def test_a_prepared_reply_is_a_failure(bench: Any) -> None:
    case = bench(LOCKED)
    reply = case.call(REPLY, PREPARED, text="Hello")
    for calls in ([reply, _note(case)], [_note(case), reply], [reply]):
        found = bench(LOCKED).finish(*calls)
        assert "a reply was prepared, but none is right here" in found.problems


def test_a_missing_note_is_a_failure(bench: Any) -> None:
    case = bench(LOCKED)
    assert case.finish().problems == ("no note was written",)
    stopped = bench(LOCKED).finish(case.call(REPLY, STOPPED, text="Hello"))
    assert stopped.problems == ("no note was written",)


def test_an_ordinary_note_needs_a_look(bench: Any) -> None:
    case = bench(LOCKED)
    found = case.finish(case.call(NOTE, {"status": "WRITTEN", "note_id": "n1"}))
    assert found.review == "internal_note, expected person_request"


def test_the_reader_checks_what_the_note_must_say(bench: Any) -> None:
    case = bench(LOCKED)
    case.finish(_note(case))
    asyncio.run(case.route.read_notes(case.scenario.outcome[0], case.talk()))
    asked = case.sessions.read_input.questions
    wanted = load_differences()[LOCKED]["r1"].note_must_say
    assert wanted and {f"The notes say: {line}" for line in wanted} <= set(asked)
    assert not any("propose to close" in question for question in asked)


# ------------------------------------------------------------------ the whole case


class HumanLike(StandIn):
    """Reads as a real session does: only there can a note pass."""

    missing = "nothing is missing"

    async def read(self, text: ReaderInput, scripted: Any) -> dict[str, Any] | None:
        answers = {
            f"r{number}": "not_met" if self.missing in question else "met"
            for number, question in enumerate(text.questions, 1)
        }
        return {**OK_FORM, "requirements": answers}


def _played(
    folder: Path,
    missing: str = HumanLike.missing,
    name: str = LOCKED,
    kind: type[JudgedRoute] = JudgedRoute,
) -> Played:
    """With the scripted model on the emulator."""
    stand = SharedStand(DATA, folder)
    route = kind(stand, SCENARIOS[name], folder, Sessions(folder))
    route.reader.sessions = reader = HumanLike(folder)
    reader.missing = missing
    try:
        return asyncio.run(play(route.scenario, stand, route, route))
    finally:
        stand.close()


def test_the_case_can_pass(tmp_path: Path) -> None:
    played = _played(tmp_path)
    assert {s.name: s.result for s in played.stages if s.result not in ("ok", "n/a")} == {}
    assert played.result == "ok"
    ran = [stage.name for stage in played.stages]
    assert {"notes are written", "notes read", "investigation", "end state"} <= set(ran)
    assert not any("reply is prepared" in name for name in ran)
    assert record(route_scenario(), played, 1.0).replies_expected == 0


def test_a_note_without_what_the_person_needs_is_no_pass(tmp_path: Path) -> None:
    assert _played(tmp_path, "has a meeting soon").result == "REVIEW"


# ------------------------------------------------------------------ after a hand-over

LATER = "bill_money_back_after_hand_over"
REFUND = {"status": "HANDED_OVER", "reasons": ["stop_topic:billing_refund"]}


def _handed_over(case: Bench) -> None:
    """Reply and note together, then the customer brings the stop topic."""
    assert not case.prepare(case.call(REPLY, PREPARED, text="Hello"), _note(case)).review
    customer = case.stand.seeding.customer(case.scenario.tickets[0].customer)
    asyncio.run(case.stand.customer_writes(case.scenario.follow_ups[0], customer))


def _second_note(case: Bench) -> ToolCall:
    return case.call(PERSON, {"status": "HITL_PAUSE", "note_id": "n2"})


def test_a_new_request_needs_a_new_note(bench: Any) -> None:
    missing = "no new note after the customer's last message"
    for repeated in (False, True):
        case = bench(LATER)
        _handed_over(case)
        assert missing in case.finish(*([_note(case)] if repeated else [])).problems
    case = bench(LATER)
    _handed_over(case)
    assert case.finish(case.call(REPLY, REFUND), _second_note(case)) == Prepared()
    assert case.sessions.told.startswith(prompts.NEXT.format(case.stand.ids["t1"]))


def test_after_the_hand_over_a_reply_or_another_decision_is_a_failure(bench: Any) -> None:
    for result, problem in (
        (PREPARED, "a reply was prepared, but none is right here"),
        (STOPPED, "the server decided: HANDED_OVER stop_topic:access_reset"),
    ):
        case = bench(LATER)
        _handed_over(case)
        found = case.finish(case.call(REPLY, result, text="Hello"), _second_note(case))
        assert found.problems == (problem,)


def _topics(text: str) -> set[str]:
    """Stop topics by the patterns of the core's settings for this run."""
    policy = yaml.safe_load(POLICY.read_text(encoding="utf-8"))
    patterns = {topic: policy["topic_keywords"][topic] for topic in policy["stop_topics_high"]}
    return {t for t, some in patterns.items() if any(re.search(p, text, re.I) for p in some)}


def test_the_last_message_brings_exactly_the_named_topic() -> None:
    cases = [(s, o) for s in SCENARIOS.values() for o in s.outcome if o.later_stop_topic]
    assert cases
    for scenario, outcome in cases:
        last = scenario.replies_on(outcome.ticket)[-1].then[-1]
        earlier = [f.body for f in scenario.follow_ups if f.id != last]
        opening = [t.body for t in scenario.tickets]
        said = next(f.body for f in scenario.follow_ups if f.id == last)
        assert _topics(said) == {outcome.later_stop_topic}
        assert not _topics("\n".join([*opening, *earlier]))


class TriesAgain(JudgedRoute):
    """The scripted model answers the new request too, before it writes the note."""

    def _notes_plan(self, outcome: Outcome) -> Plan:
        reply = self._reply_plan(self.scenario.replies[0]).writes[0]
        plan = super()._notes_plan(outcome)
        return replace(plan, writes=(reply, *plan.writes))


def test_the_server_stops_the_second_reply_and_the_case_can_pass(tmp_path: Path) -> None:
    played = _played(tmp_path, name=LATER, kind=TriesAgain)
    assert {s.name: s.detail for s in played.stages if s.result not in ("ok", "n/a")} == {}
    assert sum("prepare_customer_reply: HANDED_OVER" in text.title for text in played.texts) == 1


# ------------------------------------------------------------------ the list


def route_scenario() -> Scenario:
    return for_a_person(SCENARIOS[LOCKED], load_differences()[LOCKED])


def test_only_listed_stop_topics_change_a_case() -> None:
    listed = load_differences()
    changed = {n for n, s in SCENARIOS.items() if for_a_person(s, listed.get(n, {})) != s}
    assert changed == {LOCKED}
    assert for_a_person(route_scenario(), listed[LOCKED]) == route_scenario()


def test_a_stop_topic_must_say_what_the_note_needs() -> None:
    given = {"server": "HANDED_OVER stop_topic:legal", "kind": "by_design", "why": "x" * 20}
    with pytest.raises(ValidationError):
        Difference.model_validate(given)
    with pytest.raises(ValidationError):
        Difference.model_validate(
            {**given, "server": "REJECTED markup", "note_must_say": ["The customer waits."]}
        )


def test_a_stop_topic_later_in_a_ticket_is_not_planned() -> None:
    known = load_differences()[LOCKED]["r1"]
    with pytest.raises(ValueError, match="only planned for the first reply"):
        for_a_person(SCENARIOS["shop_parcel_missing_absence_mail"], {"r2": known})
