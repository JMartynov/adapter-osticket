"""What an unattended run (``AgentRunner``, Mode A) does with a reply that a person approved.
The core's own desk and sender prepare and send it; runs and replies share one database, as in
one installation."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from emulated import VERSIONS, Wired, wire
from saf_adapter_sdk import CanonicalTimelineEntry
from saf_core import (
    AgentRunner,
    AuthContext,
    CoreSettings,
    OrgKillSwitch,
    RunOutcome,
    TicketEvent,
)
from saf_core.config import PolicyFile
from saf_core.knowledge.engine import KnowledgeEngine
from saf_core.models import DraftReplyProposal
from saf_core.reliability import AuditTrailWriter, ExecutionLedger
from saf_core.replies import (
    RepliesConfig,
    ReplyDesk,
    ReplyGate,
    ReplyRecords,
    ReplyRules,
    ReplyState,
    ReplyStore,
)
from saf_core.replies.sender import ReplySender
from saf_storage_sqlite import init_db
from saf_testkit.approvers import made_up_approvers

from saf_adapter_osticket.emulator.model import Role, stamp

if "message_ref" not in CanonicalTimelineEntry.model_fields:
    pytest.skip(
        "needs a core with adapter API 2.2 (message_ref)",
        allow_module_level=True,
    )

TENANT = "tenant_test"
AUTH = AuthContext(tenant_id=TENANT, acl_scopes=("support",), staff_ref="staff_1")
TEXT = "Hello,\n\nplease start it once more and tell us what you see.\n\nBest regards"
SWITCH = f"tenants:\n  {TENANT}:\n    ai_enabled: true\n    customer_replies_enabled: true\n"
POLICY: dict[str, Any] = {
    "topics": {"start_problem": {"risk": "LOW"}},
    "topic_keywords": {
        "start_problem": ["does not start"],
        "billing_refund": ["refund"],
        "licensing_transfer": ["transfer licen[cs]e"],
        "access_reset": ["reset (?:my )?password"],
        "gdpr_delete": ["delete my data"],
    },
}


def _now() -> datetime:
    return datetime.now(UTC)


class Office:
    """One installation: the loop for unattended runs, and the desk for approved replies."""

    def __init__(self, tmp_path: Path, wired: Wired) -> None:
        self.wired = wired
        self.adapter = wired.adapter
        core = CoreSettings(policy=PolicyFile.model_validate(POLICY))
        db = init_db(tmp_path / "saf.db", fs_type_detector=lambda _path: "ext4")
        self.runner = AgentRunner(self.adapter, db, core)
        switch = tmp_path / "kill_switch.yaml"
        switch.write_text(SWITCH, encoding="utf-8")
        people = tmp_path / "approvers.json"
        config = RepliesConfig(enabled=True, database=tmp_path / "replies.db", approver_file=people)
        [self.approver] = made_up_approvers(people, "staff_1")
        rules = ReplyRules(AUTH, core, OrgKillSwitch(switch), config)
        gate = ReplyGate(self.adapter, KnowledgeEngine(db), rules, _now)
        records = ReplyRecords(ReplyStore(config.database), AuditTrailWriter(db), TENANT, _now)
        self.desk = ReplyDesk(gate, records, config)
        self.sender = ReplySender(gate, records, ExecutionLedger(db), config)
        self.seen = ""

    def reply(self) -> None:
        prepared = asyncio.run(self.desk.prepare(self.ticket, DraftReplyProposal(text=TEXT)))
        assert prepared.draft is not None, prepared
        review = asyncio.run(self.sender.review(prepared.draft.reply_id))
        approval = self.sender.approve(review, self.approver)
        sent = asyncio.run(self.sender.send(approval.approval_id, self.approver))
        assert sent.state == ReplyState.SENT

    def until_quiet(self, rounds: int = 6) -> list[RunOutcome]:
        """The change loop: a run for every new version of the ticket."""
        done: list[RunOutcome] = []
        for _ in range(rounds):
            version = asyncio.run(self.adapter.get_ticket_version(self.ticket))
            if version == self.seen:
                return done
            self.seen = version
            event = TicketEvent(event_id=f"change-{version}", ticket_id=self.ticket)
            done.append(asyncio.run(self.runner.run(event, AUTH, _now())))
        raise AssertionError(f"still running after {rounds} rounds")

    @property
    def ticket(self) -> str:
        return self.wired.ticket

    @property
    def notes(self) -> int:
        return self.wired.posts("/notes")


def _skipped(outcomes: list[RunOutcome]) -> list[bool]:
    return ["skipped_echo" in o.flags for o in outcomes]


@pytest.fixture(params=VERSIONS)
def office(request: pytest.FixtureRequest, tmp_path: Path) -> Office:
    wired = wire(version=request.param, replies=True, department_scopes={"1": "support"})
    # An hour old: osTicket's times have whole seconds, and "created" is a change by the customer.
    # In the same second as our reply it would not be known to be older.
    asked = stamp(_now() - timedelta(hours=1))
    message = {"kind": "client", "body": "It does not start.", "created_at": asked}
    wired.ticket = wired.add("older", created_at=asked, entries=[message])
    office = Office(tmp_path, wired)
    office.until_quiet()
    assert office.notes == 1
    return office


def test_the_own_approved_reply_causes_no_note(office: Office) -> None:
    """osTicket names the account that wrote, so the reply is also marked as the agent's own; its
    reference names it for the core's ledger."""
    office.reply()
    assert _skipped(office.until_quiet()) == [True] and office.notes == 1
    entries = asyncio.run(office.adapter.get_ticket_bundle(office.ticket)).entries
    [reply] = [e for e in entries if e.kind == "staff"]
    assert reply.message_ref == reply.entry_id and reply.is_agent_action
    assert all(e.message_ref is None for e in entries if e.kind == "internal_note")
    assert len(office.wired.emulator.desk.sent) == 1  # no run sends a reply


def test_a_change_in_the_second_of_the_reply_is_looked_at_but_causes_no_note(
    office: Office,
) -> None:
    """Nobody can tell which came first, so a run looks at the ticket. The message is answered
    already: no second note."""
    office.reply()
    desk, row = office.wired.emulator.desk, office.wired.row
    desk.add_event(row, "edited", ("user", 1), occurred_at=desk.entries(row)[-1]["created_at"])
    assert _skipped(office.until_quiet()) == [False] and office.notes == 1


def test_the_same_text_of_a_colleague_causes_a_note(office: Office) -> None:
    office.reply()
    office.until_quiet()
    office.wired.emulator.desk.add_entry(office.wired.row, Role("staff", ("staff", 2)), TEXT)
    outcomes = office.until_quiet()
    assert _skipped(outcomes) == [False, True] and office.notes == 2  # a note, then its echo


def test_the_answer_of_the_customer_causes_a_note(office: Office) -> None:
    office.reply()
    office.until_quiet()
    office.wired.emulator.desk.customer_message(office.wired.row, "It still fails.", 1)
    assert _skipped(office.until_quiet()) == [False, True] and office.notes == 2
