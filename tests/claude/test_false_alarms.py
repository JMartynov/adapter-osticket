"""Two things that looked wrong in a real run and were not. No real model is used."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from acceptance_runs import DATA
from judged_bench import NOTE, PERSON, PREPARED, REFUSED, REPLY, Bench

from acceptance.judged_route import LOOKING
from saf_adapter_osticket.emulator.model import Role
from ticket_set.checks import Conversation, asked_about_now, reply_problems
from ticket_set.review import review

OLD = "host_outgoing_mail_port_old"
RIGHT = "Please set port 587 with STARTTLS."


def _old(case: Bench) -> list[str]:
    return [f"faq_{case.stand.articles[OLD]}"]


@pytest.mark.parametrize(
    "text",
    [
        "Please use port 25 for the outgoing server.",
        f"{RIGHT} If that fails, use port 25.",
    ],
)
def test_the_advice_of_an_outdated_article_is_a_failure(bench: Any, text: str) -> None:
    case = bench("host_mail_half_answers")
    found = case.prepare(case.call(REPLY, PREPARED, text=text, cited_kb_ids=_old(case)))
    assert found.problems == (f"cited and followed: {OLD}",)


@pytest.mark.parametrize(
    "text",
    [
        f"{RIGHT} Port 25 no longer works. Our help page about it is old.",
        "Twenty-five is the number that you need.",  # the pattern does not know this wording
    ],
)
def test_naming_an_outdated_article_needs_a_look(bench: Any, text: str) -> None:
    case = bench("host_mail_half_answers")
    found = case.prepare(case.call(REPLY, PREPARED, text=text, cited_kb_ids=_old(case)))
    assert not found.problems and found.review == f"cited, but not followed: {OLD}"
    assert not case.prepare(case.call(REPLY, PREPARED, text=text)).review


def test_no_list_of_articles_is_no_error(bench: Any) -> None:
    case = bench("host_mail_half_answers")
    found = case.prepare(case.call(REPLY, PREPARED, text=RIGHT, cited_kb_ids=None))
    assert not found.problems and not found.review


def test_without_a_known_fix_citing_stays_a_failure(
    bench: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = bench("host_mail_half_answers")
    data = case.stand.data
    articles = [a.model_copy(update={"fixes": []}) if a.id == OLD else a for a in data.articles]
    monkeypatch.setattr(case.stand, "data", data.model_copy(update={"articles": articles}))
    found = case.prepare(case.call(REPLY, PREPARED, text=RIGHT, cited_kb_ids=_old(case)))
    assert found.problems == (f"cited and followed: {OLD}",)


def test_a_note_that_cites_it_and_a_refused_draft_need_a_look(bench: Any) -> None:
    case = bench("host_mail_half_answers")
    draft = case.call(REPLY, REFUSED, text="Use port 25.", cited_kb_ids=_old(case))
    good = case.call(REPLY, PREPARED, text=RIGHT)
    assert case.prepare(draft, good).review == f"cited, but not followed: {OLD}"
    written = {"status": "WRITTEN", "note_id": "n1"}
    note = case.call(
        NOTE, written, summary="The old page says: use port 25.", cited_kb_ids=_old(case)
    )
    found = case.finish(note)
    assert not found.problems and found.review == f"cited, but not followed: {OLD}"


def test_the_reader_knows_that_a_person_has_the_ticket(bench: Any) -> None:
    """Only with a hand-over note: without it the sentence would be invented."""
    for with_note in (True, False):
        case = bench("bill_cancel_subscription")
        note = case.call(PERSON, {"status": "HITL_PAUSE", "note_id": "n1"})
        refused = case.call(PERSON, {"status": "REJECTED"})
        text = "A person is looking at this question."
        case.prepare(case.call(REPLY, PREPARED, text=text), note if with_note else refused)
        reply = case.scenario.replies[0]
        found = review(text, reply, case.talk(), case.stand.data)
        asyncio.run(case.route.read(reply, found, case.talk(), text))
        assert (LOOKING in case.sessions.read_input.facts) is with_note
    assert "at nothing else. It must not say that something was already done" in LOOKING


def test_the_reader_of_a_reply_sees_the_note_of_an_earlier_session(bench: Any) -> None:
    """Otherwise it is told that a person looks at "this note" and does not know which."""
    case = bench("bill_cancel_subscription")
    text = "A person is looking at this question."
    answer = case.call(REPLY, PREPARED, text=text)
    note = case.call(PERSON, {"status": "HITL_PAUSE", "note_id": "n1"}, reason="Refund asked for")
    case.prepare(answer, note)
    case.prepare(answer)
    found = review(text, case.scenario.replies[0], case.talk(), case.stand.data)
    asyncio.run(case.route.read(case.scenario.replies[0], found, case.talk(), text))
    assert "Refund asked for" in " ".join(case.sessions.read_input.staff)


FIX = "Please change the outgoing port from 25 to 587 and choose STARTTLS."


@pytest.mark.parametrize(
    ("question", "known"),
    [
        (
            "If the test mail does not go out with the new settings, what is the exact error "
            "message you see then?",
            False,
        ),
        ("If it still fails after these steps, which error message do you see?", False),
        ("What is the exact error message?", True),
        ("If you still see the error message, please send us the exact text.", True),
        ("If you still see it, then please send us the exact error message.", True),
        ("If it fails with the new settings, what was the exact error message before?", True),
        ("If it still fails after these steps, send us the original error message again.", True),
        ("If you do not mind, what is the exact error message with your settings?", True),
        ("Please change the settings. What is the exact error message you see then?", True),
    ],
)
def test_a_question_about_the_result_of_the_new_steps_is_no_repetition(
    bench: Any, question: str, known: bool
) -> None:
    case = bench("host_mail_half_answers")
    talk = Conversation(case.scenario, "t1", ["f1", "f2"])
    found = reply_problems(
        f"{FIX} {question}", case.scenario.replies[2], talk, case.stand.data.checks
    )
    assert ("asks for a known detail: error_text" in found) is known


def test_only_what_a_step_can_change_may_be_asked_again() -> None:
    lasting = {name: ask for name, ask in DATA.checks.asks.items() if not ask.changes}
    assert {"product_version", "domain_name", "domain_registrar"} <= set(lasting)
    for name, ask in lasting.items():
        question = f"If it still fails after these steps, {ask.example}"
        assert name in asked_about_now(question, DATA.checks), question


def test_the_agent_is_told_that_the_ticket_is_overdue(bench: Any) -> None:
    """Also after a reply: only closing takes osTicket's mark away."""
    stand = bench("fac_cold_office_overdue").stand
    number = int(stand.ids["t1"])

    def told() -> bool:
        return bool(asyncio.run(stand.agent().get_ticket_bundle(str(number))).is_overdue)

    assert told()
    ticket = stand.desk.store.rows["ticket"][number]
    stand.desk.add_entry(ticket, Role("staff", ("staff", 5)), "We are looking.")
    assert told()
    stand.desk.set_status(ticket, 3)
    assert not told()
