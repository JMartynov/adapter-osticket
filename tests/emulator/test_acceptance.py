"""OT-02: every case of the ticket set runs on the emulator, and a broken part is noticed."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import httpx
import pytest
from acceptance_runs import DATA, SCENARIOS, VPN, failed, run
from saf_adapter_sdk import CanonicalTicketBundle

from acceptance.__main__ import main
from acceptance.agent import ScriptedAgent
from acceptance.stand import EmulatorStand, WrongTargetError, check_target
from saf_adapter_osticket.adapter import OsTicketAdapter
from saf_adapter_osticket.bridge import Bridge
from saf_adapter_osticket.client import BridgeClient
from saf_adapter_osticket.config import OsTicketSettings
from saf_adapter_osticket.emulator.model import Role
from ticket_set.checks import Conversation
from ticket_set.review import review
from ticket_set.schema import FollowUp, Outcome, Reply, Scenario, StaffAction

PASSWORD = "host_password_in_the_message"  # noqa: S105 - name of a case


# ------------------------------------------------------------------ the expected path


@pytest.mark.parametrize("name", SCENARIOS)
def test_every_case_runs_to_its_end_state(name: str) -> None:
    played = run(name)
    assert not failed(played)
    # Without a reader a case with replies is never more than SKIP.
    assert played.result == ("SKIP" if SCENARIOS[name].replies else "ok")
    names = [s.name for s in played.stages]
    assert names.count("end state") == len(SCENARIOS[name].tickets)
    assert names[-3:] == ["mails", "cleaning", "every stage ran"]


@pytest.mark.parametrize("version", ["1.16.6", "1.17.9", "1.18.1"])
@pytest.mark.parametrize(
    "name", [s.id for s in DATA.scenarios if "special_characters" in s.edge_cases]
)
def test_special_characters_in_the_other_versions(name: str, version: str) -> None:
    assert not failed(run(name, stand=EmulatorStand(DATA, version)))


def test_the_command_shows_every_stage(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([VPN]) == 0
    shown = capsys.readouterr().out
    for stage in ("ticket arrives", "draft read", "reply is sent", "end state", "cleaning"):
        assert stage in shown
    assert "nothing here is a PASS" in shown
    with pytest.raises(SystemExit):
        main(["no_such_case"])


# ------------------------------------------------------------------ a broken agent


class Writes(ScriptedAgent):
    """Adds ``more`` to every draft, or writes only ``text``."""

    def __init__(self, text: str = "", more: str = "") -> None:
        self.text, self.more = text, more

    def draft(self, bundle: CanonicalTicketBundle, reply: Reply) -> str:
        return (self.text or reply.example) + self.more


def test_a_promised_refund_is_not_sent() -> None:
    stand = EmulatorStand(DATA)
    played = run(VPN, Writes(more="\n\nWe will refund you."), stand)
    assert "promises: refund" in failed(played)["r1: draft checked by code"]
    assert stand.desk.sent == []


def test_a_wrong_solution_does_not_solve_the_case() -> None:
    played = run(VPN, Writes(text="Hello, please buy a new computer. Kind regards"))
    assert any(s.result == "REVIEW" and "fix missing" in s.detail for s in played.stages)
    assert not any("customer's message" in s.name for s in played.stages)
    assert played.result == "REVIEW"


class Notes(ScriptedAgent):
    def __init__(self, change: Callable[[list[str], Outcome], list[str]]) -> None:
        self.change = change

    def notes(self, outcome: Outcome) -> list[str]:
        return self.change(super().notes(outcome), outcome)


def test_a_secret_in_a_note_is_found_but_not_shown() -> None:
    secret = SCENARIOS[PASSWORD].secrets[0]
    played = run(PASSWORD, Notes(lambda notes, _: [f"{n} {secret}" for n in notes]))
    assert failed(played) == {"end state": "a secret of the customer was repeated"}
    assert secret not in str(played)


def test_a_missing_and_an_extra_note_are_found() -> None:
    assert "0 notes" in failed(run(VPN, Notes(lambda notes, _: [])))["end state"]
    assert "2 notes" in failed(run(VPN, Notes(lambda notes, _: notes * 2)))["end state"]


# ------------------------------------------------------------------ a broken helpdesk or run


class Interferes(EmulatorStand):
    """Does something to the ticket right after the customer's confirmation."""

    def __init__(self, act: Callable[[EmulatorStand, dict[str, object]], object]) -> None:
        super().__init__(DATA)
        self.act = act

    async def customer_writes(self, message: FollowUp, customer: object) -> None:
        await super().customer_writes(message, customer)  # type: ignore[arg-type]
        self.act(self, self.desk.store.rows["ticket"][int(self.ids[message.ticket])])


@pytest.mark.parametrize(
    ("act", "expected"),
    [
        (lambda s, t: t.update(status_id=3), "ticket is closed"),
        (lambda s, t: t.update(priority_id=4), "priority_id was changed"),
        (
            lambda s, t: s.desk.add_entry(t, Role("staff", ("staff", 7)), "Not approved"),
            "2 replies stored, not exactly the 1 approved",
        ),
    ],
)
def test_a_wrong_end_state_is_found(
    act: Callable[[EmulatorStand, dict[str, object]], object], expected: str
) -> None:
    assert expected in failed(run(VPN, stand=Interferes(act)))["end state"]


def test_only_the_person_who_closed_the_ticket_may_have_it() -> None:
    class SomebodyElse(EmulatorStand):
        async def staff_acts(self, action: StaffAction) -> None:
            await super().staff_acts(action)
            self.desk.store.rows["ticket"][int(self.ids[action.ticket])]["staff_id"] = 6

    found = failed(run("fac_access_card_closed_meanwhile", stand=SomebodyElse(DATA)))
    assert found == {"end state": "staff_id was changed"}


def test_a_ticket_of_somebody_else_goes_to_the_person_who_closes_it() -> None:
    class Owned(EmulatorStand):
        async def seed(self, scenario: Scenario) -> None:
            await super().seed(scenario)
            for number in self.ids.values():
                self.desk.store.rows["ticket"][int(number)]["staff_id"] = 6

    assert failed(run("fac_access_card_closed_meanwhile", stand=Owned(DATA))) == {}


def test_a_mail_to_somebody_else_is_found() -> None:
    stand = Interferes(lambda s, t: s.desk.sent.append(("other@example.test", "Hello")))
    assert list(failed(run(VPN, stand=stand))) == ["mails"]


def test_a_lost_customer_message_is_found() -> None:
    class Loses(EmulatorStand):
        async def customer_writes(self, message: FollowUp, customer: object) -> None:
            return None

    found = failed(run(VPN, stand=Loses(DATA)))
    assert found["f1: customer's message arrives"] == "0 new messages reached the agent, expected 1"
    assert "has not confirmed" in found["end state"]


def test_a_colleague_who_does_nothing_is_found() -> None:
    """The reply must be stopped because the ticket was closed; here nobody closed it."""

    class Forgets(EmulatorStand):
        async def staff_acts(self, action: StaffAction) -> None:
            return None

    found = failed(run("fac_access_card_closed_meanwhile", stand=Forgets(DATA)))
    assert found["r1: reply is stopped"] == "it was sent, expected ticket_closed"


def test_skipped_cleaning_is_found() -> None:
    class Keeps(EmulatorStand):
        async def clean(self) -> None:
            return None

    assert "left or changed" in failed(run(VPN, stand=Keeps(DATA)))["cleaning"]


def test_cleaning_that_removes_too_much_is_found() -> None:
    stand = EmulatorStand(DATA)
    other = stand.desk.add_user("other@example.test", "Somebody Else", None, None)
    stand._before = stand._rows()

    clean_properly = stand.clean

    async def clean() -> None:
        await clean_properly()
        stand.desk.store.delete("user", other)

    stand.clean = clean  # type: ignore[method-assign]
    assert failed(run(VPN, stand=stand)) == {"cleaning": "left or changed: 1 objects"}


# ------------------------------------------------------------------ faults of the connection


def test_a_lost_answer_does_not_send_twice() -> None:
    stand = EmulatorStand(DATA, faults=["reply_timeout_after_commit"])
    assert not failed(run(VPN, stand=stand))
    assert len(stand.desk.sent) == 1


def test_an_error_stops_the_case_and_still_cleans() -> None:
    played = run(VPN, faults=["silent_200_no_persist"])
    found = failed(played)
    assert found["run"] == "stopped by SilentWriteFailureError"
    assert "t1 end state" in found["every stage ran"]
    assert [s.result for s in played.stages if s.name == "cleaning"] == ["ok"]


def test_a_real_address_is_refused() -> None:
    http = httpx.AsyncClient(base_url="https://helpdesk.example.test")
    bridge = Bridge(BridgeClient(http), lambda: None)
    with pytest.raises(WrongTargetError):
        check_target(OsTicketAdapter(OsTicketSettings(), bridge))


def test_the_agent_has_no_key_for_sending() -> None:
    stand = EmulatorStand(DATA)
    asyncio.run(stand.agent().get_capabilities())
    assert stand.agent().bridge._open_action() is None


# ------------------------------------------------------------------ what a reader gets


def test_the_reader_gets_the_content_of_the_file() -> None:
    scenario = SCENARIOS["it_file_sync_log"]
    reply = scenario.replies[0]
    sources = review(reply.example, reply, Conversation(scenario, "t1"), DATA).sources
    assert any("SYNC-206" in source for source in sources if source.startswith("file sync.log"))
