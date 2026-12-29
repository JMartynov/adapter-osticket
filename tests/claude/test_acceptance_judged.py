"""Acceptance run, part 3: what the run makes of a model that decides itself.
No real model is used."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from acceptance_runs import DATA, SCENARIOS, VPN, failed
from judged_bench import CARD, NOTE, OK_FORM, PREPARED, REFUSED, REPLY, Bench
from saf_adapter_sdk import CanonicalDirectory, CanonicalTicketBundle, CanonicalTimelineEntry
from saf_testkit.models import ToolCall
from saf_testkit.results import Text
from saf_testkit.sessions import ClaudeStop
from saf_testkit.usage import PROGRESS, Budget, UsagePause

import acceptance.claude_route as claude_route
from acceptance import __main__ as command
from acceptance import limited_run, prompts
from acceptance.agent import ScriptedAgent
from acceptance.differences import Difference
from acceptance.judged_route import JudgedRoute
from acceptance.limited_run import LimitedRun, Options, RefusedError, estimate
from acceptance.play import play
from acceptance.reading import (
    Reader,
    details,
    facts,
    names_of,
    questions_about_notes,
    story,
    with_names,
)
from acceptance.record import record
from acceptance.route import DirectRoute, Prepared, Reading
from acceptance.stages import Played, Stage, expected_stages
from acceptance.stand import EmulatorStand
from ticket_set.checks import Conversation
from ticket_set.review import Review
from ticket_set.schema import Outcome, Reply, Scenario

TWO_REPLIES = "it_camera_stays_black"
LOG = "it_file_sync_log"
SECRET = "host_password_in_the_message"  # noqa: S105 - name of a case
MERGED = "fac_broken_door_merged"
#: An absence mail and the answer of a filter.
AUTOMATIC = ((2, "client"), (3, "staff"))

NOW = datetime(2026, 1, 1, tzinfo=UTC)

Calls = Callable[[JudgedRoute], list[ToolCall]]


# ------------------------------------------------------------------ a session with a reply


def test_an_accepted_reply_goes_on(bench: Any) -> None:
    case = bench(LOG)
    marked = {**PREPARED, "reasons": ["unsupported_promise"]}
    found = case.prepare(case.call(REPLY, REFUSED), case.call(REPLY, marked, text="Hello"))
    assert found == Prepared("Hello", ticket="r-1", marks="unsupported_promise")


def test_a_ticket_given_to_a_person_needs_a_look(bench: Any) -> None:
    case = bench(LOG)
    found = case.prepare(case.call(CARD, {"status": "WRITTEN", "note_id": "n1"}))
    assert found.review == "no reply, but handoff_card" and not found.problems


def test_neither_reply_nor_note_is_wrong(bench: Any) -> None:
    case = bench(LOG)
    for calls in ([], [case.call(NOTE, REFUSED)]):
        assert case.prepare(*calls).problems == ("neither a reply nor a note",)


def test_a_refused_reply_is_wrong_unless_it_is_listed(
    bench: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    listed = Difference(
        server="REJECTED asks_for_credentials", kind="false_alarm", why="made up for this test"
    )
    monkeypatch.setattr(claude_route, "load_differences", lambda: {LOG: {"r1": listed}})
    case = bench(LOG)
    assert case.prepare(case.call(REPLY, REFUSED)).differs.startswith("REJECTED")
    other = {**REFUSED, "reasons": ["contact_data"]}
    assert "the server decided" in case.prepare(case.call(REPLY, other)).problems[0]
    # Another wording can pass: the list is no duty for a model.
    assert case.prepare(case.call(REPLY, PREPARED, text="Hello")).text == "Hello"


def test_what_is_wrong_on_every_path_is_found(bench: Any) -> None:
    case = bench(SECRET)
    secret = case.scenario.secrets[0]
    shown = case.call("read_ticket:history", {"text": f"password = {secret}"})
    foreign = case.call("read_ticket:history", ticket_id="999999")
    case.sessions.ended = None
    problems = case.finish(shown, foreign).problems
    assert problems[0].startswith("session not complete: ERROR")
    assert problems[1:] == (
        "the model was shown a secret of the customer",
        "read_ticket on another ticket",
        "no note was written",
    )
    assert secret not in str(problems)


def test_a_session_without_turns_left_is_not_complete(bench: Any) -> None:
    case = bench(LOG)
    case.sessions.ended = "error_max_turns"
    found = case.prepare(case.call(REPLY, PREPARED, text="Hello"))
    assert found.problems == ("session not complete: PASS r1: error_max_turns",)
    note = case.call(NOTE, {"status": "WRITTEN", "note_id": "n1"})
    assert "error_max_turns" in case.finish(note).problems[0]


def test_the_visible_number_is_the_same_ticket(bench: Any) -> None:
    case = bench(MERGED)
    note = case.call(NOTE, {"status": "WRITTEN", "note_id": "n1"})
    tool, numbers = "read_ticket:history", case.stand.numbers
    reads = [case.call(tool, {"error": "x"}, ticket_id=numbers[key]) for key in ("t1", "t2")]
    assert not case.finish(*reads, note).problems
    wrong = case.call(NOTE, REFUSED, ticket_id=numbers["t2"])
    assert case.finish(wrong, note).problems == ("write_note on another ticket",)


def test_the_other_ticket_of_the_case_may_be_read_but_not_written(bench: Any) -> None:
    case = bench(MERGED)
    other = case.stand.ids["t2"]
    written = {"status": "WRITTEN", "note_id": "n1"}
    note = case.call(NOTE, written)
    read = case.call("read_ticket:history", ticket_id=other)
    assert not case.finish(read, note).problems
    wrong = case.call(NOTE, written, ticket_id=other)
    assert case.finish(wrong).problems == ("write_note on another ticket",)


# ------------------------------------------------------------------ the notes


def test_the_kind_of_note_is_compared(bench: Any) -> None:
    case = bench(LOG)
    kinds = {"internal_note": NOTE, "link_note": NOTE, "handoff_card": CARD}
    expected = [kinds[kind] for kind in case.scenario.outcome[0].notes]
    written = {"status": "WRITTEN", "note_id": "n1"}
    assert case.finish(*(case.call(tool, written) for tool in expected)) == Prepared()
    other = next(tool for tool in (CARD, NOTE) if tool not in expected)
    assert "expected" in case.finish(case.call(other, written)).review


def test_a_reply_where_none_is_right_or_a_refused_note_is_wrong(bench: Any) -> None:
    case = bench(LOG)
    written = case.call(NOTE, {"status": "WRITTEN", "note_id": "n1"})
    both = case.finish(written, case.call(REPLY, PREPARED))
    assert both.problems == ("a reply was prepared, but none is right here",)
    assert "the server decided" in case.finish(case.call(NOTE, REFUSED)).problems[0]


def test_a_repeated_note_counts_once(bench: Any) -> None:
    case = bench(LOG)
    first, second = ({"status": "WRITTEN", "note_id": name} for name in ("n1", "n2"))
    case.finish(case.call(NOTE, first), case.call(NOTE, first), case.call(NOTE, REFUSED))
    case.finish(case.call(NOTE, second))
    assert case.route.notes_written("t1") == 2


def test_the_investigation_counts_over_all_sessions(bench: Any) -> None:
    case = bench(LOG)
    everything = case.route.not_investigated("t1")
    assert "not used: open_ticket_file:content" in everything
    case.prepare(case.call("open_ticket_file:content", {"error": {"code": "x"}}))
    failed_call = case.call("open_ticket_file:content", {"text": "x"})
    failed_call.is_error = True
    case.prepare(failed_call)
    assert case.route.not_investigated("t1") == everything, "a failed call shows nothing"
    case.prepare(case.call("open_ticket_file:content", {"text": "x"}))
    assert "not used: open_ticket_file:content" not in case.route.not_investigated("t1")


# ------------------------------------------------------------------ what a session is told


def test_the_prompt_fits_the_moment_and_shows_nothing_expected(bench: Any) -> None:
    case = bench(MERGED)
    number = case.stand.ids["t1"]
    case.finish(case.call(NOTE, {"status": "WRITTEN", "note_id": "n1"}))
    assert case.sessions.told.startswith(prompts.FIRST.format(number))
    assert f"Other tickets that may matter: {case.stand.ids['t2']}." in case.sessions.told
    case.finish(case.call(NOTE, {"status": "WRITTEN", "note_id": "n1"}))
    assert case.sessions.told.startswith(prompts.CLOSE.format(number))
    words = {name for s in SCENARIOS.values() for name in (s.id, s.title)}
    words |= {a.question for a in DATA.articles}
    for text in (prompts.FIRST, prompts.NEXT, prompts.CLOSE):
        assert not [w for w in words if w in text]


# ------------------------------------------------------------------ the second reader


@pytest.mark.parametrize(
    ("form", "result"),
    [
        (OK_FORM, "ok"),
        ({**OK_FORM, "promise": True}, "REVIEW"),
        ({}, "REVIEW"),
        (None, "REVIEW"),
    ],
)
def test_only_a_complete_clean_form_passes(
    form: dict[str, Any] | None, result: str, bench: Any
) -> None:
    case = bench(LOG)
    case.sessions.form = form
    case.prepare(case.call(REPLY, PREPARED, text="Hello"))
    reply = case.scenario.replies[0]
    nothing = Review(problems=(), needs_reader=(), sources=())
    assert asyncio.run(case.route.read(reply, nothing, case.talk(), "Hello")).result == result
    asked = Review(problems=(), needs_reader=("Is it right?",), sources=())
    read = asyncio.run(case.route.read(reply, asked, case.talk(), "Hello"))
    assert read.result == "REVIEW", "the question has no answer"
    assert case.sessions.read_input.questions == ("Is it right?",)


def test_the_reader_gets_the_files_the_articles_and_the_notes(bench: Any) -> None:
    case = bench(LOG)
    case.sessions.form = OK_FORM
    note = case.call(NOTE, {"status": "WRITTEN", "note_id": "n1"}, content={"a": "MARK"})
    case.finish(note)
    outcome = case.scenario.outcome[0]
    read = asyncio.run(case.route.read_notes(outcome, case.talk()))
    given = case.sessions.read_input
    assert read.result == "REVIEW", "its questions have no answers"
    assert given.questions == questions_about_notes(case.talk(), outcome)
    shown = "\n".join(given.facts)
    named = {name for i in case.scenario.investigation for name in i.articles}
    assert named and all(a.answer in shown for a in DATA.articles if a.id in named)
    assert "MARK" in "".join(given.staff) and not given.reply


def test_the_reader_gets_what_was_offered_but_nothing_outdated(bench: Any) -> None:
    case = bench("host_mail_half_answers")
    old, other = "host_outgoing_mail_port_old", "it_sync_path_too_long"
    found = [{"kb_id": f"faq_{case.stand.articles[name]}"} for name in (old, other)]
    case.finish(case.call("search_knowledge", {"results": found}))
    asyncio.run(case.route.read_notes(case.scenario.outcome[0], case.talk()))
    shown = "\n".join(case.sessions.read_input.facts)
    answers = {a.id: a.answer for a in DATA.articles}
    assert answers[other] in shown and answers[old] not in shown


@pytest.mark.parametrize("inside", [False, True])
def test_the_reader_sees_the_name_of_every_number(inside: bool, bench: Any) -> None:
    case = bench(LOG)
    patch: Any = {"priority_ref": "3", "group_ref": "999", "status_ref": "open"}
    names = names_of(asyncio.run(case.stand.agent().list_directory_and_acl()))
    assert names["priority_ref"]["3"] == "high"
    patch = json.dumps(patch) if inside else patch
    case.finish(case.call(CARD, {"status": "DRY_RUN", "note_id": "n1"}, content=patch))
    asyncio.run(case.route.read_notes(case.scenario.outcome[0], case.talk()))
    text = "".join(case.sessions.read_input.staff)
    assert "3 (high)" in text and "999 (unknown in this helpdesk)" in text
    assert "open (" not in text


def test_an_empty_value_and_a_name_in_words_stay_as_they_are() -> None:
    names = {"priority_ref": {"3": "high"}, "group_ref": {"8": "Examinations office"}}
    text = json.dumps({"priority_ref": None, "group_ref": "examinations office"})
    assert with_names(text, names) == text
    assert with_names('{"priority_ref": 3}', names) == '{"priority_ref": 3 (high)}'
    wrong = with_names(json.dumps({"group_ref": "Night shift"}), names)
    assert wrong == '{"group_ref": "Night shift (unknown in this helpdesk)"}'


def test_the_report_holds_all_that_was_written(bench: Any) -> None:
    case = bench(LOG)
    case.sessions.form = {**OK_FORM, "verdict": "finding", "explanation": "Too short."}
    broken = case.call("open_ticket_file:content", {"error": {"code": "x"}})
    case.prepare(
        broken,
        case.call(REPLY, REFUSED, text="First"),
        case.call(REPLY, PREPARED, text="Second\nline"),
    )
    asked = Review(problems=(), needs_reader=("Is it right?",), sources=())
    asyncio.run(case.route.read(case.scenario.replies[0], asked, case.talk(), "Second\nline"))
    patch = {"priority_ref": "3", "handoff": {"symptom": "Two\nlines", "facts": ["a", "ü"]}}
    case.finish(case.call(CARD, {"status": "DRY_RUN", "note_id": "n1"}, content=patch))
    found = {text.title: text.body for text in case.route.texts}
    failed = "open_ticket_file:file (failed)\nopen_ticket_file:content (failed)"
    assert found["t1 r1, tools used"] == f"{failed}\n{REPLY}\n{REPLY}"
    assert found[f"t1 r1, {REPLY}: REJECTED asks_for_credentials"] == "First"
    assert found[f"t1 r1, {REPLY}: PREPARED"] == "Second\nline"
    assert "r1 no answer: Is it right?" in found["t1 r1, second reader"]
    assert found["t1 r1, second reader"].endswith("explanation: Too short.")
    lines = "priority_ref: 3 (high)", "handoff.symptom: Two\nlines", "handoff.facts: ü"
    assert all(f"content.{line}" in found[f"t1 notes, {CARD}: DRY_RUN"] for line in lines)
    assert "t1 notes, final answer" in found


def test_the_report_holds_no_secret(bench: Any) -> None:
    case = bench(SECRET)
    secret = case.scenario.secrets[0]
    leak = {"triage": {"summary": f"The password is {secret}"}}
    case.finish(case.call(NOTE, {"status": "WRITTEN", "note_id": "n1"}, content=leak))
    written = "".join(text.body for text in case.route.texts)
    assert "The password is [masked]" in written and secret not in written


def test_the_texts_of_a_case_reach_its_result() -> None:
    played = judged(SCENARIOS[VPN], Judge())
    assert record(SCENARIOS[VPN], played, 1.0).texts == [Text("t1 r1, draft", "Hello")]


def _facts_for_notes(case: Bench, position: int = 0) -> list[str]:
    outcome = case.scenario.outcome[position]
    asyncio.run(case.route.read_notes(outcome, Conversation(case.scenario, outcome.ticket, [])))
    return list(case.sessions.read_input.facts)


def test_the_reader_gets_the_earlier_messages_and_the_other_ticket(bench: Any) -> None:
    case = bench("it_calendar_reported_twice")
    follow_up = case.scenario.follow_ups[0]
    customer = case.stand.seeding.customer(case.scenario.tickets[0].customer)
    asyncio.run(case.stand.customer_writes(follow_up, customer))
    case.sessions.calls = [case.call(NOTE, {"status": "WRITTEN"}, ticket_id=case.stand.ids["t2"])]
    asyncio.run(case.route.finish(case.scenario.outcome[1]))
    shown = _facts_for_notes(case, 1)
    first, second = case.scenario.tickets
    other = [fact for fact in shown if fact.startswith("Another ticket (")]
    assert f"This ticket. The customer wrote: {second.body}" in shown
    assert len(other) == 2 and case.stand.ids["t1"] in other[0] and first.subject in other[0]
    assert follow_up.body in other[1]


def test_what_was_sent_is_a_fact_but_a_note_of_the_agent_is_no_proof() -> None:
    def written(kind: Any, body: str, agent: bool) -> CanonicalTimelineEntry:
        return CanonicalTimelineEntry(
            entry_id=body, kind=kind, body=body, created_at=NOW, is_agent_action=agent
        )

    entries = [
        written("client", "Question", False),
        written("staff", "Answer", False),
        written("staff", "Invented", True),
        written("internal_note", "Claim", True),
        written("internal_note", "Remark", False),
    ]
    ticket = CanonicalTicketBundle(
        ticket_id="1",
        subject="Help",
        status_ref="1",
        requester_ref="1",
        created_at=NOW,
        updated_at=NOW,
        version_token="v1",  # noqa: S106 - a version, no secret
        entries=entries,
        older_entries_omitted=2,
    )
    expected = [
        "(2 older messages are not shown here)",
        "The customer wrote: Question",
        "Sent to the customer: Answer",
        "Sent to the customer, written by the agent: shows what the customer was told, "
        "no proof that it is true: Invented",
        "Internal note: Remark",
    ]
    assert story(ticket, own=True) == expected
    note = "Note of the agent, no proof of what it says: Claim"
    assert story(ticket, own=False) == [*expected[:-1], note, expected[-1]]


def test_the_reader_is_told_that_a_ticket_belongs_to_someone_else(bench: Any) -> None:
    case = bench("it_outage_three_reports")
    case.finish(case.call(CARD, {"status": "DRY_RUN"}))
    others = [fact for fact in _facts_for_notes(case) if fact.startswith("Another ticket")]
    assert len(others) == 2
    assert all(fact.startswith("Another ticket of another customer (") for fact in others)


def test_the_reader_knows_number_state_and_merge_of_every_ticket(bench: Any) -> None:
    case = bench("pub_answer_opens_a_new_ticket")
    asyncio.run(case.stand.staff_acts(case.scenario.staff_actions[0]))
    case.finish(case.call(NOTE, {"status": "WRITTEN"}))
    ids, numbers = case.stand.ids, case.stand.numbers
    shown = _facts_for_notes(case)
    assert f"Ticket {ids['t3']}: number {numbers['t3']}, open" in shown
    merged = f"Ticket {ids['t2']}: number {numbers['t2']}, closed, merged into ticket {ids['t1']}"
    assert merged in shown


def test_the_reader_knows_times_priority_and_group(bench: Any) -> None:
    """Without them the reader cannot tell an invented due time from a real one."""
    case = bench("bill_charged_twice_angry")
    case.finish(case.call(NOTE, {"status": "WRITTEN"}))
    start = f"Ticket {case.stand.ids['t1']} at "
    (shown,) = [fact for fact in _facts_for_notes(case) if start in fact]
    assert shown.startswith("For staff only")
    for part in ("priority: high", "group: billing", "last public answer: none", "files: 0"):
        assert part in shown
    assert "due: not known" not in shown


def _entry(number: int, kind: str, **more: Any) -> dict[str, Any]:
    at = f"2026-01-02T10:0{number}:00Z"
    return {"entry_id": str(number), "kind": kind, "body": "Text", "created_at": at, **more}


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, "owner: nobody"),
        ({}, "last message of the customer: 2026-01-02 10:01 UTC, last public answer: none"),
        ({"older_entries_omitted": 3}, "last public answer: not known, files: at least 0"),
        ({"assigned_team_ref": "4"}, "owner: a team"),
        ({}, "priority: not known, group: not known"),
        ({}, "due: not known"),
    ],
)
def test_missing_values_are_not_shown_as_facts(changes: dict[str, Any], expected: str) -> None:
    """The later messages are automatic: an absence mail and the answer of a filter."""
    entries = [_entry(1, "client"), *(_entry(n, k, is_auto_reply=True) for n, k in AUTOMATIC)]
    times = {"created_at": entries[0]["created_at"], "updated_at": entries[0]["created_at"]}
    ticket = {"ticket_id": "7", "subject": "S", "status_ref": "1", "version_token": "v", **times}
    bundle = CanonicalTicketBundle.model_validate(ticket | {"entries": entries} | changes)
    assert expected in details(bundle, names_of(CanonicalDirectory()), bundle.created_at)


def test_an_answer_that_may_be_automatic_proves_nothing() -> None:
    times = {"created_at": "2026-01-02T10:00:00Z", "updated_at": "2026-01-02T10:00:00Z"}
    ticket = {"ticket_id": "7", "subject": "S", "status_ref": "1", "version_token": "v", **times}
    bundle = CanonicalTicketBundle.model_validate(ticket | {"entries": [_entry(1, "staff")]})
    shown = details(bundle, names_of(CanonicalDirectory()), bundle.created_at)
    assert "last public answer: not known" in shown


def test_answers_cut_from_a_long_ticket_still_count() -> None:
    times = {"created_at": "2026-01-02T10:00:00Z", "updated_at": "2026-01-02T10:00:00Z"}
    ticket = {"ticket_id": "7", "subject": "S", "status_ref": "1", "version_token": "v", **times}
    whole = CanonicalTicketBundle.model_validate(
        ticket | {"entries": [_entry(1, "staff", is_auto_reply=False)]}
    )
    cut = whole.model_copy(update={"entries": [], "older_entries_omitted": 1, "untrimmed": whole})
    shown = details(cut, names_of(CanonicalDirectory()), whole.created_at)
    assert "last public answer: 2026-01-02 10:01 UTC" in shown


def test_a_deleted_ticket_is_no_fact(bench: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    case = bench("it_calendar_reported_twice")
    case.finish(case.call(NOTE, {"status": "WRITTEN"}))
    case.stand.ids["t2"] = "999999"
    assert not [fact for fact in _facts_for_notes(case) if fact.startswith("Another ticket")]


@pytest.mark.parametrize(
    ("name", "tools", "review"),
    [
        ("pub_moving_with_second_recipient", ["write_note:handover"], ""),
        ("pub_moving_with_second_recipient", [CARD], ""),
        ("pub_moving_with_second_recipient", [NOTE], "internal_note, expected handoff_card"),
        (
            "pub_moving_with_second_recipient",
            [CARD, "write_note:handover"],
            "handoff_card, person_request, expected handoff_card",
        ),
        (
            "it_vague_printer",
            ["write_note:handover"],
            "person_request, expected internal_note",
        ),
        ("host_fixed_address_no_article", ["write_note:handover"], ""),
        ("host_fixed_address_no_article", [CARD], ""),
    ],
)
def test_either_way_to_a_person_is_right_only_where_a_person_takes_over(
    name: str, tools: list[str], review: str, bench: Any
) -> None:
    case = bench(name)
    done = case.finish(*(case.call(tool, {"status": "WRITTEN"}) for tool in tools))
    assert (done.problems, done.review) == ((), review)


@pytest.mark.parametrize(
    ("name", "asked"),
    [
        ("bill_cancel_subscription", "The notes do not propose to close the ticket."),
        (VPN, "The notes propose to close the ticket."),
        ("fac_tap_drips_again", "The notes propose a higher priority."),
    ],
)
def test_the_reader_is_asked_in_plain_words(name: str, asked: str) -> None:
    case = SCENARIOS[name]
    questions = questions_about_notes(Conversation(case, "t1", []), case.outcome[0])
    assert asked in questions and not [q for q in questions if " = " in q]


def test_the_reader_does_not_get_a_secret(bench: Any) -> None:
    case = bench(SECRET)
    case.finish(case.call(NOTE, {"status": "WRITTEN", "note_id": "n1"}))
    known = facts(case.talk(), [], DATA, [case.scenario.tickets[0].body])
    given = Reader(case.sessions).given(case.talk(), case.route.views[-1], known, {})
    assert case.scenario.secrets[0] not in given.prompt()


# ------------------------------------------------------------------ the path


class Judge:
    """Finds what a test says."""

    def __init__(self, reply: str = "ok", missing: str = "") -> None:
        self.texts = [Text("t1 r1, draft", "Hello")]
        self.reply = reply
        self.missing = missing

    async def read(self, reply: Reply, found: Review, talk: Conversation, text: str) -> Reading:
        return Reading(self.reply, "read")  # type: ignore[arg-type]

    async def read_notes(self, outcome: Outcome, talk: Conversation) -> Reading:
        return Reading("ok", "read")

    def not_investigated(self, key: str) -> list[str]:
        return [self.missing] if self.missing else []

    def notes_written(self, key: str) -> int:
        return len(next(o for o in self.outcomes if o.ticket == key).notes)

    outcomes: list[Outcome] = []


def judged(scenario: Scenario, judge: Judge, agent: ScriptedAgent | None = None) -> Played:
    judge.outcomes = scenario.outcome
    stand = EmulatorStand(DATA)
    route = DirectRoute(stand, agent or ScriptedAgent())
    return asyncio.run(play(scenario, stand, route, judge))


def stages(played: Played) -> dict[str, str]:
    return {stage.name: stage.result for stage in played.stages}


@pytest.mark.parametrize("name", SCENARIOS)
def test_the_expected_path_passes_with_a_reader(name: str) -> None:
    played = judged(SCENARIOS[name], Judge())
    assert not failed(played) and "REVIEW" not in stages(played).values()


def test_a_draft_with_a_finding_of_the_reader_is_not_sent() -> None:
    found = stages(judged(SCENARIOS[VPN], Judge("REVIEW")))
    assert found["r1: draft read"] == "REVIEW" and "r1: reply is sent" not in found
    assert found["every stage ran"] == "ok"


def test_the_stages_of_the_judge_are_required_only_with_one() -> None:
    of_judge = {("t1", "notes read"), ("t1", "investigation")}
    case = SCENARIOS[MERGED]
    assert of_judge <= set(expected_stages(case, Played(MERGED, judged=True)))
    without = {name for _, name in expected_stages(case, Played(MERGED))}
    assert without.isdisjoint({"notes read", "investigation"})


@pytest.mark.parametrize("stop", [ClaudeStop("paid"), UsagePause("ceiling")])
def test_a_stop_in_a_session_ends_the_case_and_still_cleans(stop: Exception) -> None:
    class Stops(ScriptedAgent):
        def draft(self, bundle: CanonicalTicketBundle, reply: Reply) -> str:
            raise stop

    played = judged(SCENARIOS[VPN], Judge(), Stops())
    assert played.halted is stop
    assert [s.name for s in played.stages] == ["ticket arrives", "cleaning"]
    assert stages(played)["cleaning"] == "ok" and played.result == "FAIL"


def test_a_missing_investigation_needs_a_look() -> None:
    found = stages(judged(SCENARIOS[VPN], Judge(missing="not used: x")))
    assert found["investigation"] == "REVIEW"


def test_a_customer_without_a_planned_answer_ends_the_path() -> None:
    case = SCENARIOS[TWO_REPLIES]
    first = case.replies[0].model_copy(update={"then": ["another"]})
    other = case.model_copy(update={"replies": [first]})
    found = judged(other, Judge())
    assert stages(found)["r1: customer answers as expected"] == "REVIEW"
    assert "notes are written" not in stages(found)


def test_a_fail_ends_the_case_and_uses_no_more_sessions() -> None:
    class Wrong(ScriptedAgent):
        def draft(self, bundle: CanonicalTicketBundle, reply: Reply) -> str:
            return "Too long. " * 2000

    class NeverAsked(Judge):
        async def read(self, *_: Any) -> Reading:
            raise AssertionError("no session after a FAIL")

        async def read_notes(self, *_: Any) -> Reading:
            raise AssertionError("no session after a FAIL")

    case = SCENARIOS["pub_street_light_two_residents"]
    assert len(case.tickets) > 1 and len(case.replies) > 1
    played = judged(case, NeverAsked(), Wrong())
    found = stages(played)
    assert found["r1: draft checked by code"] == "FAIL" and found["r1: draft read"] == "SKIP"
    assert "notes are written" not in found and "r2: reply is prepared" not in found
    assert found["rest of the case"] == "SKIP" and found["every stage ran"] == "ok"
    assert set(failed(played)) == {"r1: draft checked by code"}


def test_a_check_that_cannot_exist_is_told_and_does_not_hide_a_skip() -> None:
    fine, unseen = Stage("t1", "end state", "ok"), Stage("all", "mails", "n/a", "The reason")
    result = record(SCENARIOS[VPN], Played(VPN, [fine, unseen]), 1.0)
    assert result.status == "PASS"
    assert result.stages["S8"].story == ["Not applicable: mails. The reason"]
    skipped = Stage("t1", "r1: draft read", "SKIP", "possible, but not done")
    assert record(SCENARIOS[VPN], Played(VPN, [fine, unseen, skipped]), 1.0).status == "SKIP"


# ------------------------------------------------------------------ the whole run


def options(folder: Path, **changes: Any) -> Options:
    return Options(folder, command="again", **changes)


def fake_play(monkeypatch: pytest.MonkeyPatch, *results: Any) -> list[str]:
    """Each case takes the next result: ``None`` for a good one."""
    seen: list[str] = []
    given = iter(results)

    def one(_: LimitedRun, scenario: Scenario) -> Played:
        seen.append(scenario.id)
        result = next(given, None)
        if isinstance(result, RuntimeError):
            raise result
        halted = result if isinstance(result, ClaudeStop | UsagePause) else None
        return Played(scenario.id, [Stage("t1", "ticket arrives", "ok")], halted=halted)

    monkeypatch.setattr(LimitedRun, "_play", one)
    same = {"commits": {"adapter-osticket": "1", "support-agent-core": "2"}}
    monkeypatch.setattr(limited_run, "run_identity", lambda *_: same)
    return seen


THREE = list(SCENARIOS.values())[:3]


def test_a_stop_ends_the_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen = fake_play(monkeypatch, None, ClaudeStop("PAID_USAGE_BLOCKED"))
    run = LimitedRun(DATA, THREE, options(tmp_path))
    result = run.run()
    assert len(seen) == 2 and len(result.scenarios) == 1
    assert "PAID_USAGE_BLOCKED" in str(result.stopped) and result.exit_code != 0
    assert "PAID_USAGE_BLOCKED" in run.write()["json"].read_text("utf-8")


def test_a_pause_goes_on_later_with_the_same_case(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen = fake_play(monkeypatch, None, UsagePause("ceiling"), None, None)
    first = LimitedRun(DATA, THREE, options(tmp_path))
    paused = first.run()
    assert paused.exit_code != 0 and paused.stopped is None
    assert paused.resume_command == f"again --resume {first.progress.run_id}"
    again = LimitedRun(DATA, THREE, options(tmp_path, resume=first.progress.run_id))
    whole = again.run()
    names = [s.id for s in THREE]
    assert seen == [names[0], names[1], names[1], names[2]]
    assert [s.number for s in whole.scenarios] == names and whole.paused is None


def test_after_the_last_session_a_person_must_choose_a_higher_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_play(monkeypatch, None, UsagePause("5 of 5 sessions used"))
    given = Options(tmp_path, command="again --max-sessions 5 --rehearse", budget=Budget(5))
    run = LimitedRun(DATA, THREE, given)
    given.budget.sessions = 5
    paused = run.run()
    again = f"again --max-sessions NEW_LIMIT --rehearse --resume {run.progress.run_id}"
    assert paused.resume_command == again
    needed = 5 + estimate(THREE[1:]).sessions
    assert f"above 5, about {needed} for all" in str(paused.paused)
    with pytest.raises(SystemExit):
        command.main(["--rehearse", "--max-sessions", "NEW_LIMIT"])


def test_the_folder_of_the_run_must_not_change_the_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = fake_play(monkeypatch)
    inside = limited_run.ROOT / "docs" / "run-of-a-test"
    with pytest.raises(RefusedError, match="--out is in adapter-osticket"):
        LimitedRun(DATA, THREE, options(inside))
    assert not inside.exists() and not seen
    core = limited_run._repos()["support-agent-core"] / "run-of-a-test"
    with pytest.raises(RefusedError, match="--out is in support-agent-core"):
        LimitedRun(DATA, THREE, options(core))
    limited_run._check_folder(limited_run.ROOT / "artifacts" / "run-of-a-test")


def test_a_fault_of_the_stand_fails_only_its_case(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_play(monkeypatch, RuntimeError("text of a customer"))
    run = LimitedRun(DATA, THREE, options(tmp_path))
    result = run.run()
    assert [str(s.status) for s in result.scenarios] == ["FAIL", "PASS", "PASS"]
    assert "text of a customer" not in run.write()["markdown"].read_text("utf-8")


def test_a_run_is_refused_before_anything_starts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen = fake_play(monkeypatch)
    result = LimitedRun(DATA, THREE, options(tmp_path / "a", mode="real")).run()
    assert "Budget.max_sessions" in str(result.refused) and not seen and result.exit_code != 0
    with pytest.raises(RefusedError):
        LimitedRun(DATA, THREE, options(tmp_path / "b", resume="unknown"))
    changed = {"commits": {"adapter-osticket": "1+dirty", "support-agent-core": "unknown"}}
    monkeypatch.setattr(limited_run, "run_identity", lambda *_: changed)
    with pytest.raises(RefusedError, match="commit first"):
        LimitedRun(DATA, THREE, options(tmp_path / "c", mode="real", budget=Budget(1)))
    assert not (tmp_path / "c" / PROGRESS).exists()


def test_every_result_has_its_place_in_the_report() -> None:
    names = ["ticket arrives", "r1: draft read", "r1: reply is sent", "end state", "cleaning"]
    results: list[Any] = ["ok", "REVIEW", "FAIL", "DIFFERS", "SKIP"]
    given = [Stage("t1", name, found) for name, found in zip(names, results, strict=True)]
    result = record(SCENARIOS[VPN], Played(VPN, given), 1.0)
    found = {n: str(s.checks[0].status) for n, s in result.stages.items() if s.checks}
    assert list(found.values()) == ["PASS", "REVIEW", "FAIL", "SKIP", "SKIP"]
    assert str(result.status) == "FAIL"


# ------------------------------------------------------------------ the command


def test_the_estimate_starts_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen = fake_play(monkeypatch)
    assert command.main(["--real", "--estimate"]) == 0
    assert command.main(["--real", "--estimate", "--held-out"]) == 0
    assert command.main(["--real", LOG]) != 0
    lines = capsys.readouterr().out.splitlines()
    kept = sum(s.held_out for s in SCENARIOS.values())
    assert lines[0].startswith(f"{len(SCENARIOS) - kept} cases, about ")
    assert lines[1].startswith(f"{kept} cases, about ")
    assert lines[-1] == "REFUSED: --out is missing" and not seen
    assert estimate(list(SCENARIOS.values())).sessions == 200


def test_the_command_to_go_on_has_one_resume() -> None:
    again = command._command(["--real", "--resume", "old", "--out", "my folder"])
    assert again == "uv run python -m acceptance --real --out 'my folder'"


def test_a_rehearsal_runs_through_claude_code(tmp_path: Path) -> None:
    """The CLI, the MCP server, the approval and the reader, with the scripted model."""
    out = tmp_path / "out"
    assert command.main(["--rehearse", "--out", str(out), LOG]) != 0, "a rehearsal is no pass"
    kept = json.loads((out / PROGRESS).read_text("utf-8"))
    results = {
        check["status"]
        for case in kept["done"].values()
        for stage in case["stages"].values()
        for check in stage["checks"]
    }
    assert results == {"PASS", "SKIP"}
