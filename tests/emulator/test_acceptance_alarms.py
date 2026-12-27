"""OT-02: every alarm of the acceptance run goes off, and one broken case does not end the run."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from typing import Any

import pytest
from acceptance_runs import DATA, SCENARIOS, VPN, failed, run
from saf_adapter_sdk import CanonicalTicketBundle, ReplyNotPossibleError

import acceptance.__main__ as command
from acceptance.agent import ScriptedAgent
from acceptance.arrival import differences, seen
from acceptance.play import _Run
from acceptance.stages import Played, Result, Stage, expected_stages, missing_stages
from acceptance.stand import EmulatorStand, WrongTargetError
from saf_adapter_osticket.adapter import OsTicketAdapter
from ticket_set.schema import Customer, FollowUp, Reply, Scenario, StaffAction

LOG = "it_file_sync_log"
RESTART = "host_restart_does_not_help"
ARRIVES = "f1: customer's message arrives"
Change = Callable[[dict[str, Any]], dict[str, Any]]


def base64_of(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


# ------------------------------------------------------------------ what the customer wrote


class Damages(EmulatorStand):
    """The opening ticket is stored with a change that the ticket set does not know."""

    def __init__(self, change: Change) -> None:
        super().__init__(DATA)
        self.change = change

    async def _seed(self, content: dict[str, Any]) -> Any:
        tickets = [self.change(t) for t in content.get("tickets", [])]
        return await super()._seed({**content, "tickets": tickets} if tickets else content)


def _first_entry(**change: Any) -> Change:
    def changed(ticket: dict[str, Any]) -> dict[str, Any]:
        first, *others = ticket["entries"]
        return {**ticket, "entries": [{**first, **change}, *others]}

    return changed


def _first_file(**change: Any) -> Change:
    def changed(ticket: dict[str, Any]) -> dict[str, Any]:
        files = ticket["entries"][0]["files"]
        return _first_entry(files=[{**files[0], **change}])(ticket)

    return changed


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (_first_entry(body="xx"), "message 1: another text"),
        (lambda ticket: {**ticket, "subject": "xx"}, "another subject"),
        (_first_entry(files=[]), "0 files or other names, expected 1"),
        (_first_file(filename="other.log"), "1 files or other names, expected 1"),
        (_first_file(content_base64=base64_of("xx")), "a file has another content"),
    ],
)
def test_a_damaged_opening_ticket_is_found(change: Change, expected: str) -> None:
    assert expected in failed(run(LOG, stand=Damages(change)))["ticket arrives"]


def test_a_missing_important_text_is_found() -> None:
    ticket = SCENARIOS[VPN].tickets[0].model_copy(update={"kept_texts": ["not in the ticket"]})
    played = run(SCENARIOS[VPN].model_copy(update={"tickets": [ticket]}))
    assert failed(played) == {"ticket arrives": "not readable: not in the ticket"}


def test_a_lost_older_message_is_found() -> None:
    def shorter(ticket: dict[str, Any]) -> dict[str, Any]:
        return {**ticket, "entries": ticket["entries"][:-1]}

    found = failed(run("it_password_of_a_colleague", stand=Damages(shorter)))
    assert found["ticket arrives"] == "1 messages and 0 left out, expected 2"


class Rewrites(EmulatorStand):
    """The customer's next message arrives with a change."""

    def __init__(self, **change: Any) -> None:
        super().__init__(DATA)
        self.change = change

    async def customer_writes(self, message: FollowUp, customer: Customer) -> None:
        await super().customer_writes(message.model_copy(update=self.change), customer)


FOLLOWED = [s.id for s in DATA.scenarios if any(r.then for r in s.replies)]


@pytest.mark.parametrize("name", FOLLOWED)
def test_a_garbled_follow_up_is_found_in_every_case(name: str) -> None:
    found = failed(run(name, stand=Rewrites(body="xx", attachments=[])))
    assert "another text" in found[ARRIVES]


def test_a_customer_message_that_arrives_twice_is_found() -> None:
    class Doubles(EmulatorStand):
        async def customer_writes(self, message: FollowUp, customer: Customer) -> None:
            await super().customer_writes(message, customer)
            await super().customer_writes(message, customer)

    found = failed(run(VPN, stand=Doubles(DATA)))
    assert found[ARRIVES] == "2 new messages reached the agent, expected 1"


def test_a_wrong_mark_for_an_automatic_reply_is_found() -> None:
    assert failed(run(VPN, stand=Rewrites(auto_reply=True)))[ARRIVES].startswith("wrong mark")


@pytest.mark.parametrize(
    ("arrives", "expected"),
    [
        ([], "0 files or other names, expected 1"),
        (["damage_description"], "1 files or other names, expected 1"),
        (["sync_log"], None),
    ],
)
def test_the_files_of_a_follow_up_are_compared(arrives: list[str], expected: str | None) -> None:
    """No case has a file in a follow-up yet, so this one is made for the test."""
    scenario = SCENARIOS[VPN]
    first, *others = scenario.follow_ups
    with_file = first.model_copy(update={"attachments": ["sync_log"]})
    changed = scenario.model_copy(update={"follow_ups": [with_file, *others]})
    assert failed(run(changed, stand=Rewrites(attachments=arrives))).get(ARRIVES) == expected


def test_a_file_of_a_follow_up_with_another_content_is_found() -> None:
    async def check() -> list[str]:
        stand, scenario = EmulatorStand(DATA), SCENARIOS[LOG]
        await stand.seed(scenario)
        found, _ = await seen(stand, "t1")
        name = found[0].files[0][0]
        damaged = type(found[0])(found[0].text, False, ((name, b"xx"),))
        return differences(scenario.tickets[0], damaged, stand)

    assert asyncio.run(check()) == ["a file has another content"]


def test_no_message_is_written_in_the_future() -> None:
    """It would be sorted behind the customer's next message."""
    stand = EmulatorStand(DATA)
    asyncio.run(stand.seed(SCENARIOS["pub_bulky_waste_by_phone"]))
    before = [e["created_at"] for e in stand.desk.store.all("entry")]
    message = SCENARIOS["pub_bulky_waste_by_phone"].follow_ups[0]
    customer = SCENARIOS["pub_bulky_waste_by_phone"].tickets[0].customer
    asyncio.run(stand.customer_writes(message, stand.seeding.customer(customer)))
    assert max(before) <= stand.desk.store.all("entry")[-1]["created_at"]


# ------------------------------------------------------------------ replies that must not go out


def _blocked_for(reason: str) -> Scenario:
    scenario = SCENARIOS["fac_access_card_closed_meanwhile"]
    outcome = scenario.outcome[0].model_copy(update={"reply_blocked": reason})
    return scenario.model_copy(update={"outcome": [outcome]})


def test_another_reason_for_a_blocked_reply_is_found() -> None:
    found = failed(run(_blocked_for("ticket_merged")))
    assert found == {"reply is blocked: ticket_merged": "found: ticket_closed"}


def test_a_reply_that_is_not_blocked_is_found() -> None:
    class Forgets(EmulatorStand):
        async def staff_acts(self, action: StaffAction) -> None:
            return None

    found = failed(run("pub_moving_with_second_recipient", stand=Forgets(DATA)))
    assert found["reply is blocked: additional_recipients"] == "found: None"


@pytest.mark.parametrize("name", ["fac_access_card_closed_meanwhile", "fac_ticket_disappears", VPN])
def test_a_refusal_for_another_reason_is_found(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def refuses(*_: object) -> None:
        raise ReplyNotPossibleError("switched_off")

    monkeypatch.setattr(OsTicketAdapter, "send_customer_reply", refuses)
    stage = "sent" if name == VPN else "stopped"
    assert failed(run(name))[f"r1: reply is {stage}"].startswith("switched_off, expected")


def test_more_replies_than_allowed_are_found() -> None:
    scenario = SCENARIOS[VPN]
    outcome = scenario.outcome[0].model_copy(update={"max_replies": 0})
    played = run(scenario.model_copy(update={"outcome": [outcome]}))
    assert failed(played) == {"end state": "1 replies, at most 0 allowed"}


def test_the_same_text_to_another_address_is_found() -> None:
    class Misdirects(EmulatorStand):
        async def customer_writes(self, message: FollowUp, customer: Customer) -> None:
            await super().customer_writes(message, customer)
            self.desk.sent[:] = [("other@example.test", text) for _, text in self.desk.sent]

    assert list(failed(run(VPN, stand=Misdirects(DATA)))) == ["mails"]


def test_after_a_lost_answer_the_reply_is_looked_up(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def counted(name: str) -> None:
        real = getattr(OsTicketAdapter, name)

        async def call(self: OsTicketAdapter, argument: Any) -> Any:
            calls.append(name)
            return await real(self, argument)

        monkeypatch.setattr(OsTicketAdapter, name, call)

    counted("send_customer_reply")
    counted("find_customer_reply")
    assert not failed(run(VPN, faults=["reply_timeout_after_commit"]))
    assert calls.count("send_customer_reply") == 1
    assert calls[-1] == "find_customer_reply"


# ------------------------------------------------------------------ the customer's path


def test_another_answer_than_expected_is_found() -> None:
    scenario = SCENARIOS[VPN]
    reply = scenario.replies[0].model_copy(update={"then": ["f1", "f2"]})
    found = failed(run(scenario.model_copy(update={"replies": [reply]})))
    assert found["r1: customer answers as expected"] == "['f1'], expected ['f1', 'f2']"


def _without_its_last_answer(name: str) -> Scenario:
    """The customer could still write, but the case does not plan it."""
    *before, last = SCENARIOS[name].replies
    replies = [*before, last.model_copy(update={"then": []})]
    return SCENARIOS[name].model_copy(update={"replies": replies})


def test_a_possible_message_that_is_not_played_is_shown() -> None:
    played = run(_without_its_last_answer(RESTART))
    assert [s.result for s in played.stages if "not played" in s.name] == ["SKIP"]
    assert played.not_played == 1
    assert run(VPN).not_played == 0


# ------------------------------------------------------------------ the target


def test_connecting_checks_the_target(monkeypatch: pytest.MonkeyPatch) -> None:
    real = OsTicketAdapter.reply_connection

    def elsewhere(self: OsTicketAdapter) -> Any:
        return real(self).model_copy(update={"emulator": False})

    monkeypatch.setattr(OsTicketAdapter, "reply_connection", elsewhere)
    stand = EmulatorStand(DATA)
    for connect in (stand.agent, stand.approver):
        with pytest.raises(WrongTargetError):
            connect()
    assert failed(run(VPN, stand=stand))["run"] == "stopped by WrongTargetError"


# ------------------------------------------------------------------ a path that ends early


class Unsure(ScriptedAgent):
    def draft(self, bundle: CanonicalTicketBundle, reply: Reply) -> str:
        return "Hello, please buy a new computer. Kind regards"


@pytest.mark.parametrize("name", [VPN, RESTART, "fac_ticket_disappears"])
def test_a_possible_false_alarm_ends_as_review(name: str) -> None:
    """The draft is not sent. The stages after it are not missing, and nothing is called solved."""
    stand = EmulatorStand(DATA)
    played = run(name, Unsure(), stand)
    assert played.result == "REVIEW" and not failed(played)
    assert [s.name for s in played.stages if s.name.endswith("end state")] == ["end state"]
    assert stand.desk.sent == []


def test_a_change_without_approval_is_found_after_an_early_end() -> None:
    class Changes(Unsure):
        def draft(self, bundle: CanonicalTicketBundle, reply: Reply) -> str:
            stand.desk.store.rows["ticket"][int(bundle.ticket_id)]["priority_id"] = 4
            return super().draft(bundle, reply)

    stand = EmulatorStand(DATA)
    assert failed(run(VPN, Changes(), stand)) == {"end state": "priority_id was changed"}


# ------------------------------------------------------------------ every stage must have run


@pytest.mark.parametrize("judged", [False, True])
@pytest.mark.parametrize("name", SCENARIOS)
def test_each_missing_stage_is_noticed(name: str, judged: bool) -> None:
    wanted = list(expected_stages(SCENARIOS[name], Played(name, judged=judged)))
    assert {("all", "mails"), ("all", "cleaning")} <= set(wanted)
    complete = [Stage(ticket, stage, "ok") for ticket, stage in wanted]
    assert missing_stages(SCENARIOS[name], Played(name, complete, judged=judged)) == []
    for index, (ticket, stage) in enumerate(wanted):
        rest = Played(name, complete[:index] + complete[index + 1 :], judged=judged)
        assert missing_stages(SCENARIOS[name], rest) == [f"{ticket} {stage}"]


@pytest.mark.parametrize(
    ("method", "missing"),
    [
        ("finish", "t1 end state; not run: t1 notes are written"),
        ("arrived", "t1 ticket arrives"),
        ("mails", "all mails"),
    ],
)
def test_a_run_that_leaves_a_stage_out_fails(
    method: str, missing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def skipped(*_: object) -> None:
        return None

    monkeypatch.setattr(_Run, method, (lambda _: None) if method == "mails" else skipped)
    assert failed(run(VPN)) == {"every stage ran": f"not run: {missing}"}


# ------------------------------------------------------------------ errors and the exit code


class Breaks(ScriptedAgent):
    def draft(self, bundle: CanonicalTicketBundle, reply: Reply) -> str:
        if reply.ticket == "t1" and "VPN" in str(bundle.subject):
            raise KeyError("text of the customer")
        return super().draft(bundle, reply)


def test_an_unexpected_error_fails_only_its_own_case(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(command, "ScriptedAgent", Breaks)
    assert command.main([VPN, LOG]) == 1
    shown = capsys.readouterr().out
    assert "stopped by KeyError" in shown and "text of the customer" not in shown
    assert "2 scenarios: 0 ok, 1 SKIP, 0 DIFFERS, 0 REVIEW, 1 FAIL." in shown
    assert f"With a problem: {VPN}\n" in shown


def test_the_case_with_an_error_is_cleaned() -> None:
    stand = EmulatorStand(DATA)
    played = run(VPN, Breaks(), stand)
    assert not stand.left_behind()
    assert [s.result for s in played.stages if s.name == "cleaning"] == ["ok"]


def test_an_error_while_cleaning_stays_red(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(_: EmulatorStand) -> None:
        raise RuntimeError("cleaning")

    monkeypatch.setattr(EmulatorStand, "clean", broken)
    assert failed(run(VPN)) == {"cleaning": "stopped by RuntimeError"}
    assert command.main([VPN]) == 1


def test_a_stand_that_cannot_start_fails_its_case(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object) -> None:
        raise OSError("no emulator")

    monkeypatch.setattr(command, "EmulatorStand", broken)
    assert command.main([VPN]) == 1


@pytest.mark.parametrize(("result", "code"), [("ok", 0), ("SKIP", 0), ("REVIEW", 1), ("FAIL", 1)])
def test_the_exit_code_and_the_summary_follow_the_result(
    result: Result,
    code: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    played = Played(VPN, [Stage("t1", "a stage", result)])
    monkeypatch.setattr(command, "run_case", lambda *_, **__: played)
    assert command.main([VPN]) == code
    shown = capsys.readouterr().out
    assert f"1 {result}" in shown
    assert f"With a problem: {VPN if code else 'none'}" in shown


def test_the_summary_counts_what_was_not_played(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    results = iter([run(_without_its_last_answer(RESTART)), run(VPN)])
    monkeypatch.setattr(command, "run_case", lambda *_, **__: next(results))
    assert command.main([RESTART, VPN]) == 0
    shown = capsys.readouterr().out
    assert (
        "2 scenarios: 0 ok, 2 SKIP, 0 DIFFERS, 0 REVIEW, 0 FAIL. Possible messages not played: 1."
        in shown
    )
