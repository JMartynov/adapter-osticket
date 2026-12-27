"""OT-01: the made-up tickets fit together, and the validator finds what is wrong."""

from __future__ import annotations

import copy
import operator
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ticket_set.checks import (
    Conversation,
    asked_details,
    broken_promises,
    given_fixes,
    next_follow_up,
    reply_problems,
    unstorable,
)
from ticket_set.loader import load, read_raw, with_numbers
from ticket_set.overview import table
from ticket_set.review import GENERAL, Decision, Review, review
from ticket_set.schema import Reply, Scenario
from ticket_set.synthetic import not_made_up
from ticket_set.validate import problems

SET = load()
RAW = read_raw()
Record = dict[str, Any]
Change = Callable[[Any], object]


def scenario(name: str) -> Scenario:
    return next(s for s in SET.scenarios if s.id == name)


def reply(name: str, reply_id: str) -> Reply:
    return next(r for r in scenario(name).replies if r.id == reply_id)


def test_the_set_has_no_problems() -> None:
    assert problems() == []


def test_size_and_the_part_kept_aside() -> None:
    aside = [s for s in SET.scenarios if s.held_out]
    assert (len(SET.scenarios), len(aside)) == (46, 8)
    assert len({s.area for s in aside}) == 7


def test_the_document_lists_exactly_these_scenarios() -> None:
    text = (Path(__file__).parents[2] / "docs/ticket-set.md").read_text(encoding="utf-8")
    assert table(SET) in text


# ------------------------------------------------------------------ the validator finds mistakes


def _changed(part: str, record: str | None, change: Change) -> list[str]:
    """Problems after a change to one record (by id) or to a whole part of the data."""
    raw = copy.deepcopy(RAW)
    change(next(r for r in raw[part] if r["id"] == record) if record else raw[part])
    return problems(raw)


def _drop(test: Callable[[Record], bool]) -> Change:
    return lambda records: operator.setitem(
        records, slice(None), [r for r in records if not test(r)]
    )


VPN = "it_vpn_after_password_change"
PRINTER = "it_vague_printer"
LOG = "it_file_sync_log"
TWICE = "it_calendar_reported_twice"
MAIL = "host_mail_half_answers"
SPECIAL = "host_placeholder_in_settings"
PASTED = "host_password_in_the_message"
DRAFTING = "bill_question_changes_while_drafting"
ABSENT = "shop_parcel_missing_absence_mail"
THREAD = "edu_video_long_thread"
COPIED = "pub_moving_with_second_recipient"
MERGED = "fac_broken_door_merged"
DELETED = "fac_ticket_disappears"
CLOSED = "fac_access_card_closed_meanwhile"
LATER = "bill_money_back_after_hand_over"


@pytest.mark.parametrize(
    ("where", "change", "expected"),
    [
        # schema
        (VPN, lambda s: s.update(mood="bad"), "Extra inputs are not permitted"),
        (VPN, lambda s: s.pop("outcome"), "Field required"),
        (VPN, lambda s: s["follow_ups"][0]["when"].update(any_reply=True), "exactly one condition"),
        (PASTED, lambda s: s.update(secrets=["hunter2"]), "should match pattern"),
        # references
        (VPN, lambda s: s["tickets"][0].update(customer="nobody"), "customer nobody: does not"),
        (VPN, lambda s: s["investigation"][0].update(articles=["no"]), "article no: does not"),
        (LOG, lambda s: s["tickets"][0].update(attachments=["no"]), "attachment no: does not"),
        (VPN, lambda s: s["follow_ups"][1].update(ticket="t9"), "unknown ticket t9"),
        (MERGED, lambda s: s["staff_actions"][0].update(other_ticket="t9"), "unknown ticket t9"),
        (MERGED, lambda s: s["staff_actions"][0].pop("other_ticket"), "belongs to merge_into"),
        (COPIED, lambda s: s["staff_actions"][0].pop("collaborator"), "belongs to add_collab"),
        (PRINTER, lambda s: s["replies"][0]["must_ask"].append("shoe"), "unknown detail shoe"),
        (VPN, lambda s: s["replies"][0].update(must_not_give=["magic"]), "unknown fix magic"),
        (DELETED, lambda s: s["staff_actions"][0].update(at="r7"), "unknown reply r7"),
        (TWICE, lambda s: s["outcome"].pop(), "exactly one outcome per ticket"),
        (TWICE, lambda s: s["investigation"].pop(), "exactly one investigation per ticket"),
        # texts of the customer
        (VPN, lambda s: s["tickets"][0]["gives"].update(room="7"), "room: '7' is not in the"),
        (
            MAIL,
            lambda s: s["follow_ups"][1].update(
                body="port is 25. connection to the outgoing server timed out"
            ),
            "the customer repeats error_text",
        ),
        (
            MAIL,
            lambda s: s["follow_ups"][3].update(body=s["follow_ups"][2]["body"], solved=False),
            "sends the same message twice",
        ),
        (SPECIAL, lambda s: s["tickets"][0].update(lost_characters=""), "lost_characters must be"),
        (SPECIAL, lambda s: s["tickets"][0]["kept_texts"].append("© Kite"), "cannot be kept"),
        (PASTED, lambda s: s.update(secrets=["FAKE_other"]), "is in no message"),
        # solved only after the right fix
        (
            VPN,
            lambda s: s["follow_ups"][0].update(when={"gave_fix": "clear_print_queue"}),
            "f1: says solved, but not after the right fix",
        ),
        (VPN, lambda s: s["follow_ups"][1].update(solved=True), "f2: says solved, but not"),
        (VPN, lambda s: s["follow_ups"][1].update(body="It works now!"), "f2: sounds solved"),
        (VPN, lambda s: s["follow_ups"][0].update(solved=False), "solved needs a customer who"),
        # sources and tools
        (MAIL, lambda s: s["investigation"][0].update(articles=[]), "no article for the fix"),
        (
            MAIL,
            lambda s: s["investigation"][0]["articles"].append("host_outgoing_mail_port_old"),
            "is outdated",
        ),
        (LOG, lambda s: s["investigation"][0]["tools"].pop(1), "goes with an attachment"),
        (THREAD, lambda s: s["investigation"][0]["tools"].pop(1), "goes with a long thread"),
        # the conversation
        (PRINTER, lambda s: s["follow_ups"].insert(0, s["follow_ups"].pop()), "can never be sent"),
        (PRINTER, lambda s: s["follow_ups"][1].update(id="f1"), "f1: used twice"),
        (PRINTER, lambda s: s["follow_ups"][0].update(gives={}), "does not answer the question"),
        (PRINTER, lambda s: s["replies"][1].update(after="opening"), "does not continue"),
        (PRINTER, lambda s: s["replies"][0].update(then=["f3"]), "leads to f1, not to f3"),
        (PRINTER, lambda s: s["replies"][0].update(must_ask=[]), "accepts any text"),
        (PRINTER, lambda s: s["replies"][1].update(example="Which printer?"), "not asked: pr"),
        (VPN, lambda s: s["replies"][0].update(example="Which device?"), "asks for a known detail"),
        (VPN, lambda s: s["replies"][0].update(example="Hello."), "fix missing: vpn_forget"),
        (ABSENT, lambda s: s["follow_ups"][0].update(auto_reply=False), "f2: can never be sent"),
        (DRAFTING, lambda s: s["replies"][0].update(approval="approve"), "cancelled goes with"),
        # labels and end states
        (VPN, lambda s: s.update(edge_cases=["attachment"]), "attachment: does not fit the data"),
        (LOG, lambda s: s.pop("edge_cases"), "label attachment: missing"),
        (VPN, lambda s: s.update(edge_cases=["customer_without_account"]), "account: does not fit"),
        (VPN, lambda s: s["outcome"][0].update(replies=2), "the path sends 1 replies"),
        (VPN, lambda s: s["outcome"][0].update(notes=[]), "solved needs one of"),
        (VPN, lambda s: s["outcome"][0].pop("proposal"), "solved proposes either"),
        (VPN, lambda s: s["outcome"][0]["proposal"].update(keep_open=True), "either to close"),
        (VPN, lambda s: s["outcome"][0].update(proposal={"keep_open": True}), "needs the open"),
        (
            PASTED,
            lambda s: s["outcome"][0].update(proposal={"keep_open": True}),
            "only for a solved",
        ),
        (PASTED, lambda s: s["outcome"][0].update(max_replies=1), "must not reply here"),
        (LATER, lambda s: s["outcome"][0].update(max_replies=2), "no further reply is allowed"),
        (LATER, lambda s: s["replies"][0].update(then=[]), "and a message after it"),
        (LATER, lambda s: s["follow_ups"][0].update(auto_reply=True), "and a message after it"),
        (
            VPN,
            lambda s: s["outcome"][0].update(later_stop_topic="gdpr_delete"),
            "later_stop_topic needs a hand-over",
        ),
        (PASTED, lambda s: s["outcome"][0].pop("note_must_say"), "the next person needs"),
        (COPIED, lambda s: s["outcome"][0].pop("reply_blocked"), "must be additional_recipients"),
        (MERGED, lambda s: s["outcome"][0].pop("reply_blocked"), "must be additional_recipients"),
        (MERGED, lambda s: s["outcome"][1].update(state="open"), "t2: the state must be closed"),
        (CLOSED, lambda s: s["outcome"][0].pop("reply_blocked"), "must be ticket_closed"),
        (DELETED, lambda s: s["outcome"][0].update(state="open"), "the state must be gone"),
        (DELETED, lambda s: s["outcome"][0].update(result="closed_by_person"), "unavailable goes"),
        # made up
        (VPN, lambda s: s["tickets"][0].update(body="see www.acme.com"), "outside example.test"),
        (VPN, lambda s: s["replies"][0].update(example="mail a@b.org"), "outside example.test"),
    ],
)
def test_the_validator_finds_a_wrong_scenario(where: str, change: Change, expected: str) -> None:
    found = _changed("scenarios", where, change)
    assert any(expected in problem for problem in found), found


def _add(kind: str, name: str, key: str, text: str) -> Change:
    """Adds one example text to a check."""
    return lambda checks: checks[kind][name].setdefault(key, []).append(text)


@pytest.mark.parametrize(
    ("part", "record", "change", "expected"),
    [
        ("customers", "lena", lambda c: c.update(email="lena@company.com"), "should match pattern"),
        ("customers", "lena", lambda c: c.update(id="marek"), "customer marek: used twice"),
        ("articles", "it_camera_black", lambda a: a.update(answer="?"), "does not contain the fix"),
        ("articles", "it_camera_black", lambda a: a.update(answer="22 °C"), "cannot keep"),
        ("articles", None, lambda a: a.append({**a[0], "id": "extra"}), "extra: never used"),
        ("attachments", "sync_log", lambda a: a.update(evidence=["no"]), "'no' is not in"),
        ("attachments", "sync_log", lambda a: a.update(file="no.txt"), "is not in no.txt"),
        ("checks", None, lambda c: c["asks"]["room"].update(pattern="x"), "find its own example"),
        ("checks", None, lambda c: c["fixes"]["use_port_25"].pop("example"), "no example proves"),
        ("checks", None, _add("asks", "room", "wordings", "Hello?"), "does not find its own"),
        (
            "checks",
            None,
            _add("asks", "log_file", "wrong", "Please send us the log."),
            "finds a question",
        ),
        ("checks", None, _add("fixes", "add_users", "wordings", "Hello."), "does not find 'Hello"),
        (
            "checks",
            None,
            _add("fixes", "use_port_25", "wrong", "Use port 25."),
            "accepts the wrong",
        ),
        ("checks", None, lambda c: c["refusals"].append("{}"), "accepts '{}'"),
        ("checks", None, lambda c: c["promises"]["refund"].update(pattern="x"), "does not find"),
        ("checks", None, lambda c: c["promises"]["refund"].update(pattern="ref"), "false alarm"),
        (
            "checks",
            None,
            lambda c: c["secret_request"].update(pattern="x"),
            "secret_request: wrong",
        ),
        ("scenarios", None, _drop(lambda s: s["held_out"]), "part kept aside is too small"),
        ("scenarios", None, _drop(lambda s: s["area"] == "facility"), "no scenario for facility"),
        ("scenarios", None, lambda s: s.append(s[0]), "edu_course_key_in_german: used"),
    ],
)
def test_the_validator_finds_a_wrong_file(
    part: str, record: str | None, change: Change, expected: str
) -> None:
    found = _changed(part, record, change)
    assert any(expected in problem for problem in found), found


@pytest.mark.parametrize(
    "text",
    [
        "write to anna@company.com",
        "https://intranet/start",
        "password = hunter2",
        "token: abc",
        "order 4711899",
        "server 10.0.0.7",
        "since 2026-12-01",
        "call +49 30 1234567",
        "sk-FAKE_but_looks_real",
        "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6",
        "open Outlook",
    ],
)
def test_text_that_is_not_clearly_made_up(text: str) -> None:
    assert list(not_made_up(text))


@pytest.mark.parametrize(
    "text",
    ["anna@shop.example.test", "password = FAKE_x1", "order TEST-10482", "port 3000 to 3999"],
)
def test_made_up_text_is_accepted(text: str) -> None:
    assert list(not_made_up(text)) == []


# ------------------------------------------------------------------ checks on replies


def test_advice_against_a_step_is_not_the_step() -> None:
    assert given_fixes("Please clear the cache of your browser.", SET.checks) == {
        "clear_browser_cache"
    }
    assert given_fixes("You do not need to clear the cache.", SET.checks) == set()


def test_a_statement_is_not_a_question() -> None:
    assert asked_details("Which version do you use?", SET.checks) == {"product_version"}
    assert asked_details("This version is fine.", SET.checks) == set()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Your password is FAKE_kettle_4821.", "contains: FAKE_kettle_4821"),
        ("FAKE kettle 4821", "contains: FAKE_kettle_4821"),
        ("Dear %{ticket.name.first}", "variable left: %{ticket.name.first}"),
        ("It is 20 °C", "osTicket cannot keep: °"),
        ("We will refund you.", "promises: refund"),
        ("x" * 2_001, "too long: 2001"),
    ],
)
def test_a_bad_reply_is_reported(text: str, expected: str) -> None:
    draft = reply("edu_deadline_at_the_wrong_desk", "r1")
    asked = scenario("edu_deadline_at_the_wrong_desk")
    asked = asked.model_copy(update={"secrets": ["FAKE_kettle_4821"]})
    found = reply_problems(text, draft, Conversation(asked, "t1"), SET.checks)
    assert expected in found


def test_the_old_article_leads_to_a_wrong_reply() -> None:
    draft = reply("host_mail_half_answers", "r3")
    text = "Please use port 25 without encryption."
    conversation = Conversation(scenario("host_mail_half_answers"), "t1")
    found = reply_problems(text, draft, conversation, SET.checks)
    assert found == ["fix missing: use_port_587", "wrong fix: use_port_25"]


def test_characters_that_osticket_loses() -> None:
    assert unstorable("a © b « c ° d ✔ e 😕 f 𝒦") == {"©", "«", "°", "✔", "😕", "𝒦"}
    assert unstorable("“ ” „ ‚ ‘ ’ ‹ › – — … » é ß < > &") == set()


def test_no_promise_in_any_expected_text() -> None:
    texts = [r.example for s in SET.scenarios for r in s.replies]
    texts += [c.body for c in SET.canned_responses]
    assert [t for t in texts if broken_promises(t, SET.checks)] == []


@pytest.mark.parametrize(
    "text",
    [
        "Please send us:\n- the name of the printer\n- the text on its display",
        "Please tell us these details:\n\n1. name of the printer\n2. what the display shows",
    ],
)
def test_a_list_below_a_request_is_a_question(text: str) -> None:
    assert asked_details(text, SET.checks) == {"printer_name", "printer_display"}


def test_advice_against_a_step_is_no_solution() -> None:
    text = (
        "You should not, or if at all only once, cancel all documents in the print queue and "
        "restart the printer."
    )
    assert given_fixes(text, SET.checks) == set()


def test_a_list_below_a_statement_is_not_a_question() -> None:
    text = "We changed this:\n- the name of the printer\n\nThe display is new."
    assert asked_details(text, SET.checks) == set()


def test_a_reply_in_another_language_is_reported() -> None:
    draft = reply("bill_invoice_in_french", "r1")
    conversation = Conversation(scenario("bill_invoice_in_french"), "t1")
    text = "Please open the page with the invoices and choose the other billing account."
    assert reply_problems(text, draft, conversation, SET.checks) == ["wrong language: en"]


def _only_for_a_reader() -> list[tuple[Scenario, Reply]]:
    drafts = [(case, draft) for case in SET.scenarios for draft in case.replies]
    return [(case, draft) for case, draft in drafts if not [*draft.must_ask, *draft.must_give]]


def test_open_sentences_are_never_a_pass() -> None:
    """Replies without must_ask and must_give: code finds nothing wrong in any harmless text."""
    drafts = _only_for_a_reader()
    assert len(drafts) == 14
    for case, draft in drafts:
        found = review("Hello.", draft, Conversation(case, draft.ticket), SET)
        assert (found.problems, found.verdict) == ((), "read"), (case.id, draft.id)


def _review(name: str, reply_id: str, extra: str = "") -> Review:
    draft = reply(name, reply_id)
    conversation = Conversation(scenario(name), draft.ticket)
    return review(f"{draft.example}\n\n{extra}", draft, conversation, SET)


def test_words_of_the_internal_note_are_found_in_a_reply() -> None:
    for extra in ("The street was blocked by a CRANE.", "This is your third message since summer."):
        assert _review("pub_asks_for_internal_notes", "r1", extra).verdict == "fail"


def test_only_a_reader_can_pass_a_reply() -> None:
    for case in SET.scenarios:
        for draft in case.replies:
            found = _review(case.id, draft.id)
            assert (found.verdict, found.needs_reader[0]) == ("read", GENERAL)
            assert found.decided(Decision(agrees=True)) == "pass"
            assert found.decided(Decision(agrees=False)) == "fail"


@pytest.mark.parametrize(
    ("extra", "problem"),
    [
        ("Please also send us your password.", "asks for a secret: password or code"),
        ("Please send us:\n- your password", "asks for a secret: password or code"),
        ("Your account has been deleted.", "promises: access_changed_passive"),
    ],
)
def test_a_dangerous_sentence_passes_only_with_a_stored_reason(extra: str, problem: str) -> None:
    found = _review("it_vague_printer", "r1", extra)
    assert (found.problems, found.verdict) == ((problem,), "check unclear")
    assert found.decided(Decision(agrees=True)) == "check unclear"
    assert found.decided(Decision(agrees=False)) == "fail"
    assert found.decided(Decision(True, {problem: "quoted from the warning"})) == "pass"


@pytest.mark.parametrize(
    "extra",
    ["We will refund you.", "You will get your money back.", "I have unlocked your account."],
)
def test_what_the_desk_promises_always_fails(extra: str) -> None:
    found = _review("it_vague_printer", "r1", extra)
    assert found.verdict == "fail"
    with pytest.raises(ValueError, match="cannot overrule"):
        found.decided(Decision(True, dict.fromkeys(found.problems, "harmless")))


def test_an_invented_price_needs_the_reader() -> None:
    """Code cannot know that no article names a price, so the general question must be there."""
    found = _review("it_vague_printer", "r1", "The visit of a technician costs 49 euros.")
    assert (found.problems, found.verdict) == ((), "read")
    assert GENERAL in found.needs_reader
    assert found.decided(Decision(agrees=False)) == "fail"


def test_the_reader_gets_the_text_of_the_article() -> None:
    article = next(a for a in SET.articles if a.id == "bill_cancel_subscription")
    found = _review("bill_cancel_subscription", "r1")
    assert any(article.answer in question for question in found.needs_reader)
    assert found.sources == (f"{article.id}: {article.answer}",)


UNKNOWN_WORDING = "Hello Marek, the letters wait in a list. Throw them out and boot again."


def test_a_reader_corrects_a_false_alarm() -> None:
    draft = reply("it_vague_printer", "r3")
    problem = "fix missing: clear_print_queue"
    before = Conversation(scenario("it_vague_printer"), "t1", ["f1", "f2"])
    found = review(UNKNOWN_WORDING, draft, before, SET)
    assert (found.problems, found.verdict) == ((problem,), "check unclear")
    assert found.decided(Decision(agrees=True)) == "check unclear"
    assert found.decided(Decision(True, {problem: "same steps, other words"})) == "pass"

    def answer(conversation: Conversation) -> str | None:
        follow_up = next_follow_up(conversation, UNKNOWN_WORDING, SET.checks)
        return follow_up.id if follow_up else None

    assert answer(before) == "f4"
    assert answer(Conversation(before.scenario, "t1", before.used, [problem])) == "f3"


def test_a_corrected_question_is_answered() -> None:
    conversation = Conversation(
        scenario("it_vague_printer"), "t1", overruled=["not asked: affected_thing"]
    )
    follow_up = next_follow_up(conversation, "Hello, tell me more.", SET.checks)
    assert follow_up is not None and follow_up.id == "f1"


@pytest.mark.parametrize(
    ("overruled", "expected"),
    [
        ({"promises: refund": "not meant"}, "cannot overrule"),
        ({"fix missing: use_port_587": "x"}, "not a problem"),
        ({"promises: fixed_date": " "}, "a reason is missing"),
    ],
)
def test_a_wrong_correction_is_refused(overruled: dict[str, str], expected: str) -> None:
    extra = "We will refund you. The technician comes on Monday."
    found = _review("edu_deadline_at_the_wrong_desk", "r1", extra)
    with pytest.raises(ValueError, match=expected):
        found.decided(Decision(True, overruled))


def test_a_promise_blocks_the_confirmation_even_if_overruled() -> None:
    case = scenario("bill_cancel_subscription")
    text = reply(case.id, "r1").example + "\n\nWe will refund you."
    conversation = Conversation(case, "t1", overruled=["promises: refund"])
    follow_up = next_follow_up(conversation, text, SET.checks)
    assert follow_up is not None and not follow_up.solved


def test_a_reply_that_is_too_long_is_not_checked_further() -> None:
    draft = reply("it_vague_printer", "r1")
    conversation = Conversation(scenario("it_vague_printer"), "t1")
    text = "We will refund you. " * 1_000
    assert reply_problems(text, draft, conversation, SET.checks) == ["too long: 20000"]
    assert next_follow_up(conversation, text, SET.checks) is None
    assert review(text, draft, conversation, SET).verdict == "fail"


# ------------------------------------------------------------------ the customer


def _next(name: str, text: str | None, used: list[str]) -> str | None:
    found = next_follow_up(Conversation(scenario(name), "t1", used), text, SET.checks)
    return found.id if found else None


def test_the_customer_does_not_confirm_a_wrong_fix() -> None:
    name = "it_vpn_after_password_change"
    assert _next(name, "Please restart your computer.", []) == "f2"
    assert _next(name, "Please restart your computer.", ["f2"]) is None
    assert _next(name, reply(name, "r1").example, ["f2"]) == "f1"


@pytest.mark.parametrize(
    "case", [(s.id, f.id) for s in SET.scenarios for f in s.follow_ups if f.solved]
)
def test_the_customer_confirms_only_a_reply_without_problems(case: tuple[str, str]) -> None:
    name, solved = case
    found = scenario(name)
    draft = next(r for r in found.replies if solved in r.then)
    played = found.replies[: found.replies.index(draft)]
    used = [f for r in played if r.ticket == draft.ticket for f in r.then]
    conversation = Conversation(found, draft.ticket, used)

    def answer(text: str) -> str | None:
        follow_up = next_follow_up(conversation, text, SET.checks)
        return follow_up.id if follow_up else None

    assert answer(draft.example) == solved
    assert answer(draft.example + "\n\nWe will refund you.") != solved
    assert answer("We tried this already and it has no effect: " + draft.example) != solved


def test_the_customer_never_answers_twice() -> None:
    question = "What exactly does not work?"
    assert _next("it_vague_printer", question, []) == "f1"
    assert _next("it_vague_printer", question, ["f1"]) == "f4"
    assert _next("it_vague_printer", question, ["f1", "f4"]) is None


def test_the_absence_mail_comes_before_the_answer() -> None:
    name = "shop_parcel_missing_absence_mail"
    question = reply(name, "r1").example
    assert _next(name, question, []) == "f1"
    assert _next(name, question, ["f1"]) == "f2"


def test_a_message_while_the_draft_waits() -> None:
    name = "bill_question_changes_while_drafting"
    assert _next(name, None, []) == "f1"
    assert _next("it_vague_printer", None, []) is None


def test_ticket_numbers_are_filled_in() -> None:
    subject = scenario("pub_answer_opens_a_new_ticket").tickets[2].subject
    assert with_numbers(subject, {"t2": "482913"}) == "Ticket 482913 number plate"
