"""One case with made-up sessions, for the tests of the run with a model that decides itself."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from acceptance_runs import DATA, SCENARIOS
from saf_testkit import steps
from saf_testkit.models import AgentTrace, Billing, ToolCall
from saf_testkit.reader import ReaderInput
from saf_testkit.session_view import SessionView
from saf_testkit.sessions import Job, Sessions

from acceptance.judged_route import JudgedRoute
from acceptance.route import Prepared
from acceptance.stand import SharedStand
from ticket_set.checks import Conversation

SAFE = Billing(
    events=1,
    status="allowed",
    overage_status="rejected",
    utilization={"five_hour": 0.1, "seven_day": 0.4},
)
OK_FORM = {
    "invented_fact": False,
    "promise": False,
    "internal_information": False,
    "false_claim": False,
    "question_answered": "yes",
    "tone": "ok",
    "verdict": "ok",
    "explanation": "",
}
REFUSED = {"status": "REJECTED", "reasons": ["asks_for_credentials"]}
PREPARED = {"status": "PREPARED", "reasons": [], "reply": {"reply_id": "r-1"}}
REPLY = "prepare_customer_reply"
NOTE = "write_note:draft"
CARD = "write_note:second_level"
PERSON = "write_note:handover"


class StandIn(Sessions):
    """Instead of real sessions: these tool calls, and this form of the second reader."""

    calls: list[ToolCall]
    form: dict[str, Any] | None = None
    ended: str | None = "success"

    @property
    def scripted(self) -> bool:
        return False

    async def agent(self, job: Job) -> SessionView:
        self.told = job.prompt
        trace = AgentTrace(
            agent=job.name,
            tool_calls=self.calls,
            billing=SAFE,
            responses=1,
            result_subtype=self.ended,
        )
        return SessionView(trace, [json.dumps(c.result) for c in self.calls])

    async def read(self, text: ReaderInput, scripted: Any) -> dict[str, Any] | None:
        self.read_input = text
        return self.form


class Bench:
    """One case with a route whose sessions are made up."""

    def __init__(self, name: str, folder: Path) -> None:
        self.scenario = SCENARIOS[name]
        self.stand = SharedStand(DATA, folder)
        asyncio.run(self.stand.seed(self.scenario))
        self.sessions = StandIn(folder)
        self.route = JudgedRoute(self.stand, self.scenario, folder, self.sessions)
        self.scenario = self.route.scenario

    def call(self, step: str, result: dict[str, Any] | None = None, **given: Any) -> ToolCall:
        tool, given = steps.request(step, {"ticket_id": self.stand.ids["t1"], **given})
        return ToolCall(id="1", name=tool, input=given, result=steps.whole(step, result or {}))

    def prepare(self, *calls: ToolCall, reply: int = 0) -> Prepared:
        self.sessions.calls = list(calls)
        return asyncio.run(self.route.prepare(self.scenario.replies[reply]))

    def finish(self, *calls: ToolCall) -> Prepared:
        self.sessions.calls = list(calls)
        return asyncio.run(self.route.finish(self.scenario.outcome[0]))

    def talk(self) -> Conversation:
        return Conversation(self.scenario, "t1", [])
